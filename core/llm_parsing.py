"""
Shared JSON-extraction helpers for parsing LLM output.

Every LLM-facing component (Reasoner, PlannerAgent, LLMRouter, AgentLoop)
used to reimplement its own slightly-different version of "strip <think>
blocks, strip markdown fences, try json.loads, fall back to regex-extracting
the first {...} or [...] block." That duplication meant a fix in one place
(e.g. handling a new model's quirks) didn't propagate to the others.

This module is the single place that logic lives.
"""

import json
import re

_THINK_BLOCK_RE = re.compile(r"<think>[\s\S]*?</think>")
# gpt-oss uses OpenAI's "harmony" channel format rather than <think> tags.
# Ollama normally splits it into a separate `thinking` field, but the
# markers leak into the text on some versions/quantizations -- strip them
# so JSON extraction isn't reading an analysis channel as the answer.
_HARMONY_RE = re.compile(
    r"<\|(?:start|end|channel|message|return|constrain)\|>|"
    r"^\s*(?:analysis|commentary|assistantfinal|final)\s*(?=[\{\[])",
    re.IGNORECASE | re.MULTILINE,
)
_FENCE_RE = re.compile(r"```(?:json)?")
_OBJECT_RE = re.compile(r"\{[\s\S]*\}")
_ARRAY_RE = re.compile(r"\[[\s\S]*\]")


# Valid JSON string escapes. Anything else after a backslash is illegal
# JSON -- and a Windows path written naturally is full of illegal ones.
# The 2026-08-01 eval showed this silently killing whole tasks: the model
# emitted a perfectly sensible read_file action, json.loads rejected it on
# the "\d" of a path, and the loop reported "I couldn't determine a valid
# action" having never called the tool at all.
_VALID_ESCAPES = set('"\\/bfnrtu')

# A JSON string that starts with a drive letter is a Windows path, and in a
# Windows path EVERY backslash is literal -- including the ones that happen
# to spell valid JSON escapes. "C:\Users\me\Desktop\bfs.py" would otherwise
# json.loads into a string containing a backspace character (\b) followed by
# "fs.py", which is far worse than a parse error because it fails silently.
# Nobody embeds a tab or newline inside a Windows path, so treating these
# strings as fully literal is unambiguously right.
_WINPATH_RE = re.compile(r'"([A-Za-z]:\\[^"]*)"')


def _escape_windows_paths(text: str) -> str:
    """
    Escape lone backslashes inside drive-letter strings, leaving pairs that
    are already escaped alone.

    A blanket `.replace("\\", "\\\\")` was wrong: when the model emitted
    correctly-escaped JSON ("C:\\\\Users\\\\me") it escaped it a second time,
    yielding a path with literal doubled separators. Windows tolerates
    those so files still landed in the right place, which is why it went
    unnoticed until parameter capture put the paths in the eval report
    (2026-08-03).
    """
    def _fix(match):
        raw = match.group(1)
        out = []
        i = 0
        while i < len(raw):
            if raw[i] == "\\":
                if i + 1 < len(raw) and raw[i + 1] == "\\":
                    out.append("\\\\")      # already an escaped pair -- keep
                    i += 2
                    continue
                out.append("\\\\")          # lone separator -- escape it
                i += 1
                continue
            out.append(raw[i])
            i += 1
        return '"' + "".join(out) + '"'
    return _WINPATH_RE.sub(_fix, text)


def repair_json_escapes(text: str) -> str:
    r"""
    Make LLM-emitted JSON containing Windows paths parseable.

        {"path": "C:\Users\me\bfs.py"}  ->  {"path": "C:\\Users\\me\\bfs.py"}

    Two passes:
      1. Any double-quoted string starting with a drive letter has ALL of its
         backslashes escaped (in a path they are always literal).
      2. Elsewhere, only backslashes that aren't part of a valid JSON escape
         are escaped, so genuine \n, \", \\ and \uXXXX round-trip unchanged.
    """
    if "\\" not in text:
        return text

    text = _escape_windows_paths(text)

    out = []
    in_string = False
    escaped = False
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if in_string:
            if escaped:
                out.append(ch)
                escaped = False
                i += 1
                continue
            if ch == "\\":
                nxt = text[i + 1] if i + 1 < n else ""
                if nxt in _VALID_ESCAPES:
                    out.append(ch)
                    escaped = True
                else:
                    out.append("\\\\")   # lone backslash -> escaped backslash
                i += 1
                continue
            if ch == '"':
                in_string = False
            out.append(ch)
            i += 1
            continue
        if ch == '"':
            in_string = True
        out.append(ch)
        i += 1
    return "".join(out)


def clean_llm_text(text: str) -> str:
    """Strip <think>...</think> reasoning blocks and markdown code fences."""
    if not text:
        return ""
    cleaned = _THINK_BLOCK_RE.sub("", text)
    cleaned = _HARMONY_RE.sub("", cleaned)
    cleaned = _FENCE_RE.sub("", cleaned).strip()
    return cleaned.strip("`").strip()


def extract_json_object(text: str) -> dict:
    """
    Best-effort extraction of a single JSON object from arbitrary LLM text.
    Returns {} if nothing parseable is found.
    """
    clean = clean_llm_text(text)

    try:
        data = json.loads(repair_json_escapes(clean))
        if isinstance(data, dict):
            return data
    except (json.JSONDecodeError, ValueError):
        pass

    match = _OBJECT_RE.search(clean)
    if match:
        try:
            data = json.loads(repair_json_escapes(match.group()))
            if isinstance(data, dict):
                return data
        except (json.JSONDecodeError, ValueError):
            pass

    return {}


def extract_action_list(text: str) -> list:
    """
    Best-effort extraction of a list of {"action": ..., "parameters": ...}
    dicts from arbitrary LLM text. Accepts either a JSON array or a single
    JSON object (wrapped into a 1-item list). Returns [] if nothing usable
    is found.
    """
    clean = clean_llm_text(text)

    def _valid_actions(data):
        if isinstance(data, list):
            return [a for a in data if isinstance(a, dict) and "action" in a]
        if isinstance(data, dict) and "action" in data:
            return [data]
        return []

    try:
        data = json.loads(repair_json_escapes(clean))
        result = _valid_actions(data)
        if result:
            return result
    except (json.JSONDecodeError, ValueError):
        pass

    match = _ARRAY_RE.search(clean)
    if match:
        try:
            data = json.loads(repair_json_escapes(match.group()))
            result = _valid_actions(data)
            if result:
                return result
        except (json.JSONDecodeError, ValueError):
            pass

    match = _OBJECT_RE.search(clean)
    if match:
        try:
            data = json.loads(repair_json_escapes(match.group()))
            result = _valid_actions(data)
            if result:
                return result
        except (json.JSONDecodeError, ValueError):
            pass

    return []


def parse_single_action(text: str, fallback_answer: str = None) -> dict:
    """
    Parse a single {"action": ..., "parameters": ...} dict from LLM text.
    Falls back to a final_answer action wrapping the raw text (or a
    caller-supplied fallback string) if nothing valid is found.
    Also tolerates the LLM writing "action_name(args)" instead of a bare name.
    """
    data = extract_json_object(text)

    if isinstance(data, dict) and "action" in data:
        raw_name = data["action"]
        if isinstance(raw_name, str) and "(" in raw_name:
            data["action"] = raw_name.split("(")[0].strip()
        data.setdefault("parameters", {})
        return data

    return {"action": "final_answer",
            "parameters": {"answer": fallback_answer if fallback_answer is not None else text}}
