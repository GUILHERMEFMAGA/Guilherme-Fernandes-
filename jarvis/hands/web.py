"""Open websites and search the web (no accounts, no API keys)."""
from __future__ import annotations

import logging
import re
import urllib.request
from html.parser import HTMLParser
from urllib.parse import parse_qs, quote_plus, urlsplit

from core.cancel import run_cancellable
from core.safety import BROWSER_PROCESSES, SafetyError
from core.text import fold, truncate
from core.tools import Prepared, Tool, ToolContext, ToolError, ToolResult, schema
from hands.windows import wait_for_new_window

log = logging.getLogger(__name__)

# The "lite" page: the full HTML page answers automated requests with a challenge (seen on CI).
SEARCH_URL = "https://lite.duckduckgo.com/lite/?kl=br-pt&q="
BROWSER_SEARCH_URL = "https://duckduckgo.com/?kl=br-pt&q="
_USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
               "Chrome/130.0 Safari/537.36")

SITES = {
    "youtube": "https://www.youtube.com", "google": "https://www.google.com",
    "gmail": "https://mail.google.com", "whatsapp": "https://web.whatsapp.com",
    "whatsapp web": "https://web.whatsapp.com", "instagram": "https://www.instagram.com",
    "facebook": "https://www.facebook.com", "netflix": "https://www.netflix.com",
    "github": "https://github.com", "maps": "https://maps.google.com",
    "google maps": "https://maps.google.com", "wikipedia": "https://pt.wikipedia.org",
}


def normalize_url(raw: str) -> str:
    """Accept only http(s) addresses; never files, scripts or custom protocols."""
    text = (raw or "").strip().strip("\"'<>")
    if fold(text) in SITES:
        return SITES[fold(text)]
    if not text or "\\" in text or any(ord(c) < 32 for c in text):
        raise ToolError(f"Endereço inválido: {raw!r}")
    if not re.match(r"https?://", text, re.I):
        if re.match(r"[a-z][a-z0-9+.-]*:(?![0-9])", text, re.I):
            raise SafetyError("Só abro endereços de sites (http e https).")
        if " " in text or "." not in text:
            raise ToolError(f"'{raw}' não é um endereço de site. Use web_search para pesquisar.")
        text = "https://" + text
    text = text.replace(" ", "%20")
    parts = urlsplit(text)
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        raise ToolError(f"Endereço inválido: {raw!r}")
    if parts.username or parts.password:
        raise SafetyError("Endereços com usuário e senha embutidos não são permitidos.")
    return text


class _ResultParser(HTMLParser):
    """Titles, links and snippets from DuckDuckGo's lite results page."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.results: list[dict] = []
        self._field: str | None = None
        self._ad = False

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        classes = (attributes.get("class") or "").split()
        if tag == "tr":
            self._ad = "result-sponsored" in classes
        if self._ad:
            return
        if tag == "a" and "result-link" in classes:
            url = attributes.get("href") or ""
            if "duckduckgo.com/y.js" in url:  # advertisement
                return
            target = parse_qs(urlsplit(url).query).get("uddg")
            self.results.append({"title": "", "url": target[0] if target else url, "snippet": ""})
            self._field = "title"
        elif tag == "td" and "result-snippet" in classes and self.results:
            self._field = "snippet"

    def handle_endtag(self, tag):
        if (tag == "a" and self._field == "title") or (tag == "td" and self._field == "snippet"):
            self._field = None

    def handle_data(self, data):
        if self._field and self.results:
            self.results[-1][self._field] += data


def parse_results(page: str, limit: int = 5) -> list[dict]:
    parser = _ResultParser()
    parser.feed(page)
    cleaned = []
    for item in parser.results:
        title = " ".join(item["title"].split())
        if title and item["url"].startswith(("http://", "https://")):
            cleaned.append({"title": title, "url": item["url"], "snippet": " ".join(item["snippet"].split())})
    return cleaned[:limit]


class WebFetcher:
    def fetch(self, url: str, timeout: float = 10) -> str:
        request = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT,
                                                       "Accept-Language": "pt-BR,pt;q=0.9"})
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - fixed https URL
            charset = response.headers.get_content_charset() or "utf-8"
            return response.read(800_000).decode(charset, "replace")


# -------------------------------------------------------------------------------- tools
def _open_browser(ctx: ToolContext, url: str) -> None:
    try:
        ctx.desktop.shell.open_url(url)
    except OSError as exc:
        raise ToolError(f"Não consegui abrir o navegador: {exc.strerror or exc}.") from exc


def _prepare_site(args: dict, ctx: ToolContext) -> Prepared:
    return Prepared(dict(args, _url=normalize_url(args["url"])))


def _open_site(args: dict, ctx: ToolContext) -> ToolResult:
    url = args["_url"]
    before = {w.handle for w in ctx.desktop.windows.list_windows()}
    _open_browser(ctx, url)
    window, matched = wait_for_new_window(
        ctx, before, lambda w: w.process_name.lower() in BROWSER_PROCESSES, timeout=8)
    if window is not None and matched:
        ctx.session.turn_window = ctx.session.last_window = window.handle
        ctx.cancel.sleep(1.0)
    return ToolResult(True, f"Abri {url} no navegador.")


def _web_search(args: dict, ctx: ToolContext) -> ToolResult:
    query = args["query"].strip()
    if not query:
        raise ToolError("Diga o que pesquisar.")
    browser_url = BROWSER_SEARCH_URL + quote_plus(query)
    if args.get("open_browser"):
        _open_browser(ctx, browser_url)
        return ToolResult(True, f"Abri a pesquisa por '{query}' no navegador.")
    try:
        page = run_cancellable(lambda: ctx.desktop.web.fetch(SEARCH_URL + quote_plus(query)), ctx.cancel)
        results = parse_results(page)
    except (OSError, ValueError) as exc:
        log.info("Web search failed: %s", exc)
        results = []
    if not results:
        _open_browser(ctx, browser_url)
        return ToolResult(True, f"Não consegui ler os resultados, então abri a pesquisa por '{query}' "
                                "no navegador.")
    text = "\n".join(f"{index}. {r['title']}: {truncate(r['snippet'], 250)} ({r['url']})"
                     for index, r in enumerate(results, 1))
    return ToolResult(True, f"Resultados da busca por '{query}':", {"text": text}, untrusted=True)


def tools() -> list[Tool]:
    return [
        Tool("open_site", "Abre um site no navegador.",
             schema({"url": {"type": "string", "maxLength": 1000, "description": "Endereço ou nome do site"}},
                    ("url",)),
             _open_site, prepare=_prepare_site, once=True),
        Tool("web_search", "Pesquisa na internet e devolve os primeiros resultados.",
             schema({"query": {"type": "string", "maxLength": 300},
                     "open_browser": {"type": "boolean", "default": False,
                                      "description": "true para só mostrar no navegador"}}, ("query",)),
             _web_search, once=True),
    ]
