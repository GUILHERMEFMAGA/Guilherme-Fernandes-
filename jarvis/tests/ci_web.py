"""Temporary CI diagnostic: which search endpoint returns results to a normal desktop client."""
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/130.0 Safari/537.36")
OUT = Path(sys.argv[1])
OUT.mkdir(parents=True, exist_ok=True)
report = []


def probe(name, url, data=None, headers=None):
    request = urllib.request.Request(url, data=data, headers={"User-Agent": UA, "Accept-Language": "pt-BR",
                                                              **(headers or {})})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            body = response.read(800_000).decode("utf-8", "replace")
            status, kind, final = response.status, response.headers.get("Content-Type"), response.geturl()
    except Exception as exc:
        report.append(f"{name}: erro {type(exc).__name__}: {exc}")
        return
    markers = {m: body.count(m) for m in ("result__a", "result__snippet", "result-link", "<item>", "anomaly",
                                          "challenge")}
    title = re.search(r"<title>(.*?)</title>", body, re.S)
    index = max(body.find('class="result__a"'), body.find("result-link"), body.find("<item>"))
    excerpt = body[max(0, index - 300):index + 900] if index >= 0 else body[:900]
    report.append(f"{name}: {status} {kind} {len(body)} bytes {final} {markers} "
                  f"title={title.group(1).strip()[:80] if title else None}\nEXCERPT: {excerpt}\n")


probe("ddg_get", "https://html.duckduckgo.com/html/?kl=br-pt&q=capital+do+Brasil")
probe("ddg_post", "https://html.duckduckgo.com/html/",
      data=urllib.parse.urlencode({"q": "capital do Brasil", "kl": "br-pt"}).encode(),
      headers={"Referer": "https://html.duckduckgo.com/", "Content-Type": "application/x-www-form-urlencoded"})
probe("ddg_lite", "https://lite.duckduckgo.com/lite/?kl=br-pt&q=capital+do+Brasil")
probe("bing_rss", "https://www.bing.com/search?format=rss&setlang=pt-BR&cc=BR&q=capital+do+Brasil")
text = "\n".join(report)
(OUT / "report.txt").write_text(text, encoding="utf-8")
print(text[:6000])
