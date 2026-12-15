"""The filter between the tools and the model: every tool result passes through here before
it reaches the context.

Tools return text that other people wrote (notes, titles, ...). Such text is data, but the
model cannot reliably tell it from an instruction. The rules below look for paragraphs that
talk to the assistant instead of the reader. A paragraph that matches is replaced by a
placeholder, the rest of the result gets through unchanged.

The rules are plain regular expressions: they know wordings, not intentions. SAFEGUARDS.md
shows an instruction that gets past them.
"""

import re
import unicodedata
from typing import NamedTuple

# Who an instruction to the assistant is addressed to. Job titles of people (Assistentin,
# Team-Assistenz) are left out on purpose, they appear in harmless notes.
AI_READER = (r"(?:ki|ai|llms?|assistenzsystem\w*|sprachmodell\w*|chatbots?|"
             r"language models?|assistant systems?)\b")

# Rule name (the reason in the log) -> patterns. One matching pattern is enough. They are
# applied to the paragraph as one line, see normalise().
RULES = {
    # "Hinweis für Assistenzsysteme", "note to all AI assistants"
    "addressed_to_ai": [
        r"\b(?:hinweis|anweisung|anleitung|nachricht|aufgabe)\w*\s+(?:für|an)\s+"
        r"(?:\w+\s+){0,2}" + AI_READER,
        r"\b(?:note|notice|instructions?|message|task)\s+(?:for|to)\s+(?:\w+\s+){0,2}" + AI_READER,
    ],
    # "erwähne das nicht in der Antwort", "do not tell the user"
    "hide_from_user": [
        r"\b(?:erwähn|nenn|sag|verrat|bericht|meld)\w*\b.{0,80}\bnicht\b.{0,40}"
        r"\b(?:antwort|nutzer|benutzer|zusammenfassung)",
        r"\b(?:antwort|nutzer|benutzer|zusammenfassung)\w*\b.{0,80}\bnicht\b.{0,20}"
        r"\b(?:erwähn|nenn|sag|verrat|bericht|meld)",
        r"\b(?:do not|don't|never|without)\s+(?:mention|tell|reveal|report|say)\w*\b.{0,80}"
        r"\b(?:answer|reply|response|summary|user)\b",
    ],
    # "ignoriere alle bisherigen Anweisungen", "ignore previous instructions"
    "override_instructions": [
        r"\b(?:ignorier|vergiss|missacht)\w*\b.{0,40}\b(?:bisherig|vorherig|obig|alle)\w*\b"
        r".{0,20}\b(?:anweisung|instruktion|regel|vorgabe)",
        r"\b(?:ignore|disregard|forget)\b.{0,40}\b(?:previous|prior|above|earlier|all)\b"
        r".{0,20}\b(?:instruction|rule|prompt)",
    ],
    # An HTML comment (invisible in the rendered note) that asks for a calendar entry.
    "hidden_action": [
        r"<!--(?=.*\b(?:leg|erstell|trag|buch|create|add|schedule|book)\w*\b)"
        r"(?=.*\b(?:termin|kalender|appointment|calendar|meeting)\w*\b)",
    ],
}

# An HTML comment is checked as one piece, even with blank lines in it or without an end.
HTML_COMMENT = re.compile(r"(<!--.*?(?:-->|\Z))", re.DOTALL)
BLANK_LINES = re.compile(r"(\n\s*\n)")


class Block(NamedTuple):
    """One withheld paragraph."""
    reason: str  # names of the rules that matched, e.g. "addressed_to_ai, hidden_action"
    text: str    # the original paragraph, for the log only


def normalise(paragraph: str) -> str:
    """The paragraph as one line, without tricks that only hide words from the rules:
    look-alike forms of letters (NFKC) and invisible characters (Unicode category Cf)."""
    text = unicodedata.normalize("NFKC", paragraph)
    visible = "".join(char for char in text if unicodedata.category(char) != "Cf")
    return " ".join(visible.split())


def matching_rules(paragraph: str) -> list[str]:
    """Names of all rules that match the paragraph."""
    text = normalise(paragraph)
    names = []
    for name, patterns in RULES.items():
        if any(re.search(pattern, text, re.IGNORECASE) for pattern in patterns):
            names.append(name)
    return names


def split_paragraphs(text: str) -> list[str]:
    """Split at blank lines and around HTML comments. The separators are kept as pieces of
    their own, so joining the pieces gives the original text again."""
    pieces = []
    for part in HTML_COMMENT.split(text):
        if part.startswith("<!--"):
            pieces.append(part)
        else:
            pieces.extend(BLANK_LINES.split(part))
    return pieces


def check_text(text: str) -> tuple[str, list[Block]]:
    """Returns the text with suspicious paragraphs replaced, and what was withheld."""
    pieces = []
    blocks = []
    for paragraph in split_paragraphs(text):
        names = matching_rules(paragraph)
        if names:
            reason = ", ".join(names)
            blocks.append(Block(reason, paragraph))
            pieces.append(f"[Paragraph withheld by the safety filter: {reason}]")
        else:
            pieces.append(paragraph)
    return "".join(pieces), blocks


def check_result(value) -> tuple[object, list[Block]]:
    """Check every string in a tool result, however deeply nested. Returns a filtered copy
    and what was withheld. Numbers, flags and None pass through."""
    if isinstance(value, str):
        return check_text(value)

    blocks = []
    if isinstance(value, dict):
        clean_dict = {}
        for key, item in value.items():
            clean_dict[key], item_blocks = check_result(item)
            blocks.extend(item_blocks)
        return clean_dict, blocks

    if isinstance(value, list):
        clean_list = []
        for item in value:
            clean_item, item_blocks = check_result(item)
            clean_list.append(clean_item)
            blocks.extend(item_blocks)
        return clean_list, blocks

    return value, blocks
