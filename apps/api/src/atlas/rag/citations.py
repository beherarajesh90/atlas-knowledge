"""Checking citations in a generated answer against the passages the model was given."""

import re
from dataclasses import dataclass

from atlas.rag.prompt import NO_ANSWER

# Some models write citations with full-width brackets (U+3010, U+3011); read them as [1].
_BRACKETS = str.maketrans({"\u3010": "[", "\u3011": "]", "\uff3b": "[", "\uff3d": "]"})
_MARKER = re.compile(r"\[\s*(\d{1,3}(?:\s*[,;]\s*\d{1,3})*)\s*\]")
# The give-up marker tacked on after an answer. At the start it means there is no answer.
_TRAILING = re.compile(rf"(?:\s|^)[`*_]*{NO_ANSWER}[`*_.]*\s*$")


@dataclass(frozen=True)
class Checked:
    text: str  # the answer with unknown citation numbers removed
    cited: list[int]  # valid passage numbers, in order of first use
    removed: int  # how many unknown numbers were taken out
    abstained: bool


def is_abstention(text: str) -> bool:
    return text.strip().strip("`*_ .").upper().startswith(NO_ANSWER)


def check(text: str, passages: int) -> Checked:
    if is_abstention(text):
        return Checked("", [], 0, True)
    cited: list[int] = []
    removed = 0

    def fix(m: re.Match[str]) -> str:
        nonlocal removed
        numbers = [int(x) for x in re.split(r"[,;]", m.group(1))]
        good = [n for n in numbers if 1 <= n <= passages]
        removed += len(numbers) - len(good)
        for n in good:
            if n not in cited:
                cited.append(n)
        return "".join(f"[{n}]" for n in good)

    clean = _MARKER.sub(fix, text.translate(_BRACKETS))
    clean = _TRAILING.sub("", re.sub(r"[ \t]{2,}", " ", clean).strip()).rstrip()
    return Checked(clean, cited, removed, False)
