"""Small text helpers shared by several modules."""
from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher


def fold(text: str) -> str:
    """Casefold, strip accents and collapse spaces: "Área  de Trabalho" -> "area de trabalho"."""
    normalized = unicodedata.normalize("NFKD", text or "")
    without_accents = "".join(ch for ch in normalized if not unicodedata.combining(ch))
    return " ".join(without_accents.casefold().split())


def words(text: str) -> list[str]:
    """Accent-free lowercase words of ``text``."""
    return re.findall(r"[a-z0-9]+", fold(text))


def similarity(a: str, b: str) -> float:
    return SequenceMatcher(None, fold(a), fold(b)).ratio()


def truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)] + "…"


_YES = {"sim", "s", "confirmo", "confirmar", "confirma", "confirmado", "confirm", "pode", "claro", "ok",
        "okay", "isso", "autorizo", "positivo", "manda"}
_NO = {"nao", "n", "cancela", "cancelar", "cancelado", "para", "pare", "parar", "negativo", "deixa",
       "nunca", "jamais", "nega", "negado"}


def parse_yes_no(text: str) -> bool | None:
    """Interpret a short spoken/typed answer. Any negative word wins; unknown -> None."""
    tokens = words(text)
    if not tokens or len(tokens) > 6:
        return None
    if any(token in _NO for token in tokens):
        return False
    if any(token in _YES for token in tokens):
        return True
    return None


_STOP_PHRASES = {"para", "pare", "parar", "para tudo", "pare tudo", "cancela", "cancelar",
                 "cancela tudo", "stop", "chega", "silencio", "fica quieto", "cala a boca"}


def is_stop_command(text: str) -> bool:
    return " ".join(words(text)) in _STOP_PHRASES


_WEEKDAYS = ["segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira",
             "sábado", "domingo"]


def describe_now(now) -> str:
    """"Agora: terça-feira, 22/12/2026, 14:30" without depending on the OS locale."""
    return f"Agora: {_WEEKDAYS[now.weekday()]}, {now.day:02d}/{now.month:02d}/{now.year}, {now:%H:%M}"
