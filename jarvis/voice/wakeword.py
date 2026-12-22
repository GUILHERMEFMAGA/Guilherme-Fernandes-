"""Find the wake word ("Jarvis") in a transcription."""
from __future__ import annotations

import re
from difflib import SequenceMatcher

from core.text import fold

_VARIANTS = {"jarvis", "jarves", "jarvi", "jarviz", "jarvys", "jervis", "djarvis", "djarves", "djarvi",
             "garvis", "jarbis", "javis", "jarviss", "charvis", "jarvez"}
# Words that may come before the wake word ("oi Jarvis", "ok, Jarvis").
_GREETINGS = {"ei", "hey", "ok", "okay", "oi", "ola", "alo", "e", "a", "o", "ai", "bom", "dia", "boa",
              "tarde", "noite", "entao"}
_STRIP = " \t\r\n,.!?:;-–—…\"'"


def _is_wake(candidate: str, wake: str) -> bool:
    if candidate == wake or (wake == "jarvis" and candidate in _VARIANTS):
        return True
    return len(candidate) >= 5 and SequenceMatcher(None, candidate, wake).ratio() >= 0.83


def split_wake_word(text: str, wake: str = "jarvis") -> tuple[bool, str]:
    """``(True, command)`` if the sentence is addressed to the assistant, else ``(False, text)``.

    The wake word may open the sentence ("Jarvis, abre...") or close it ("abre..., Jarvis").
    """
    text = (text or "").strip()
    wake = fold(wake)
    tokens = list(re.finditer(r"\w+", text))
    folded = [fold(match.group()) for match in tokens]
    for start in range(min(4, len(folded))):
        if not all(word in _GREETINGS for word in folded[:start]):
            break
        for span in (1, 2):  # sometimes written as two words: "Jar vis"
            if start + span <= len(folded) and _is_wake("".join(folded[start:start + span]), wake):
                return True, text[tokens[start + span - 1].end():].strip(_STRIP)
    if len(folded) > 1 and _is_wake(folded[-1], wake):
        return True, text[:tokens[-1].start()].strip(_STRIP)
    return False, text
