"""
Heuristic citation/reference extraction from ingested document text
(design doc Phase 4: "citation extraction").

Deliberately regex/heuristic-based rather than LLM-based: reference lists
in real papers commonly run 30-100+ entries, and asking an LLM to extract
each one accurately (and paying for the tokens) is both slower and less
reliable than pattern-matching the numbering scheme that's already there.
This won't be perfect on every PDF-extraction layout, but it's fast,
deterministic, and free.
"""

import re

_SECTION_HEADING_RE = re.compile(
    r"(?im)^\s*(references|bibliography|works cited)\s*$"
)
_NEXT_SECTION_RE = re.compile(
    r"(?im)^\s*(appendix|acknowledg[e]?ments?|supplementary material)\b"
)
_BRACKET_NUM_RE = re.compile(r"(?m)^\s*\[(\d+)\]\s*")
_DOT_NUM_RE = re.compile(r"(?m)^\s*(\d{1,3})\.\s+")
_YEAR_PARENS_RE = re.compile(r"\(\d{4}[a-z]?\)")

_MAX_CITATIONS = 200
_MIN_LEN = 15


def _isolate_reference_section(text: str) -> str:
    match = _SECTION_HEADING_RE.search(text)
    if not match:
        return ""
    tail = text[match.end():]
    stop = _NEXT_SECTION_RE.search(tail)
    if stop:
        tail = tail[:stop.start()]
    return tail.strip()


def _split_numbered(section: str, pattern: re.Pattern) -> list:
    matches = list(pattern.finditer(section))
    if len(matches) < 2:
        return []
    entries = []
    for i, m in enumerate(matches):
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(section)
        entry = section[start:end].strip()
        entry = " ".join(entry.split())  # normalise whitespace/line-wraps
        if len(entry) >= _MIN_LEN:
            entries.append(entry)
    return entries


def _split_by_year_heuristic(section: str) -> list:
    """
    Fallback for reference lists with no numbering (e.g. plain APA-style
    hanging indents, where line-wrap info is usually lost after PDF text
    extraction anyway). Treats each line containing a "(YYYY)" pattern as
    the start of a new entry.
    """
    lines = [l.strip() for l in section.splitlines() if l.strip()]
    entries, current = [], []
    for line in lines:
        if _YEAR_PARENS_RE.search(line) and current:
            entries.append(" ".join(current))
            current = [line]
        else:
            current.append(line)
    if current:
        entries.append(" ".join(current))
    return [e for e in entries if len(e) >= _MIN_LEN]


def extract_citations(text: str) -> list:
    """
    Best-effort extraction of individual reference/citation entries from a
    document's full text. Returns [] if no references section is found or
    nothing parseable turns up — this is a "nice to have," not something
    callers should assume always succeeds.
    """
    if not text:
        return []

    section = _isolate_reference_section(text)
    if not section:
        return []

    entries = _split_numbered(section, _BRACKET_NUM_RE)
    if not entries:
        entries = _split_numbered(section, _DOT_NUM_RE)
    if not entries:
        entries = _split_by_year_heuristic(section)

    return entries[:_MAX_CITATIONS]
