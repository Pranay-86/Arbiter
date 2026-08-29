"""
LLM-output parsing, path resolution, and output formatting.

Regression cover for bugs #7, #11, #12, #13 (see PROJECT_REPORT.md Part VI):
harmony channel markers, Windows paths breaking JSON, %VAR% expansion, and
search snippets being discarded.
"""

import os
from pathlib import Path


def run(t):
    from core.llm_parsing import (repair_json_escapes, extract_json_object,
                                  extract_action_list, clean_llm_text)

    t.section("harmony channel format (gpt-oss)")
    h = ('<|channel|>analysis<|message|>I should search.<|end|><|start|>'
         'assistant<|channel|>final<|message|>'
         '{"action": "search_web", "parameters": {"query": "x"}}')
    t.check("channel markers stripped", extract_json_object(h).get("action") == "search_web")
    t.check("bare assistantfinal prefix",
            extract_json_object('assistantfinal{"true_intent": "open notepad"}')
            .get("true_intent") == "open notepad")
    t.check("<think> blocks still stripped",
            extract_json_object('<think>hmm</think>\n```json\n{"action":"final_answer"}\n```')
            .get("action") == "final_answer")
    t.check("prose with 'final analysis' untouched",
            clean_llm_text("The final analysis is that Python 3.14 is current.")
            .startswith("The final analysis"))

    t.section("Windows paths in JSON (bug #11)")
    d = extract_json_object(r'{"action":"read_file","parameters":{"path":"C:\does_not_exist_12345.txt"}}')
    t.check("invalid \\d escape repaired", d.get("action") == "read_file", d)
    t.check("path preserved exactly",
            d.get("parameters", {}).get("path") == r"C:\does_not_exist_12345.txt", d)
    d = extract_json_object(r'{"action":"write_file","parameters":{"path":"C:\Users\chenn\Desktop\bfs.py","content":"print(1)"}}')
    t.check("\\b (valid escape!) not corrupted to backspace",
            d["parameters"]["path"] == r"C:\Users\chenn\Desktop\bfs.py", d)
    d = extract_json_object(r'{"action":"write_file","parameters":{"path":"C:\tmp\a.py","content":"a\nb"}}')
    t.check("path literal + real \\n coexist",
            d["parameters"]["path"] == "C:\\tmp\\a.py" and d["parameters"]["content"] == "a\nb", d)
    a = extract_action_list(r'[{"action":"open_file","parameters":{"path":"C:\Users\x\notes.txt"}}]')
    t.check("action lists repaired too",
            len(a) == 1 and a[0]["parameters"]["path"] == r"C:\Users\x\notes.txt", a)

    t.section("already-escaped paths must not be escaped again (2026-08-03)")
    import json as _json
    # Build the JSON text character-exactly: a correctly-escaped Windows path
    # uses TWO backslashes per separator, and \n means a newline.
    bs2 = chr(92) * 2
    proper = ('{"action":"write_file","parameters":{"path":"C:' + bs2 + 'Users'
              + bs2 + 'me' + bs2 + 'fib.py","content":"a=1' + chr(92) + 'nb=2"}}')
    expected = _json.loads(proper)["parameters"]      # what json.loads gives
    got = extract_json_object(proper)["parameters"]   # what Arbiter gives
    t.check("correct JSON round-trips exactly like json.loads", got == expected,
            f"{got!r} != {expected!r}")
    t.check("path keeps single separators",
            got["path"] == "C:" + chr(92) + "Users" + chr(92) + "me" + chr(92) + "fib.py",
            repr(got["path"]))
    t.check("content newline is a real newline", got["content"] == "a=1\nb=2",
            repr(got["content"]))
    # And the unescaped form (bug #11) must still be repaired.
    unescaped = '{"path":"C:' + chr(92) + 'Users' + chr(92) + 'me' + chr(92) + 'fib.py"}'
    t.check("unescaped path still repaired",
            extract_json_object(unescaped)["path"]
            == "C:" + chr(92) + "Users" + chr(92) + "me" + chr(92) + "fib.py",
            repr(extract_json_object(unescaped)))

    t.section("genuine escapes must survive")
    d = extract_json_object(r'{"a":"line1\nline2","b":"say \"hi\"","c":"back\\slash","d":"\u00e9"}')
    t.check("newline", d.get("a") == "line1\nline2")
    t.check("quote", d.get("b") == 'say "hi"')
    t.check("double backslash", d.get("c") == "back\\slash")
    t.check("unicode", d.get("d") == "\u00e9")
    src = '{"action": "search_web", "parameters": {"query": "python version"}}'
    t.check("valid JSON round-trips unchanged", repair_json_escapes(src) == src)
    t.check("no-backslash fast path", repair_json_escapes('{"a":"b"}') == '{"a":"b"}')

    t.section("environment variable expansion (bug #12)")
    from agent.agent_loop import AgentLoop
    L = AgentLoop.__new__(AgentLoop)
    os.environ["USERPROFILE"] = r"C:\Users\testuser"
    acts = L._resolve_paths([{"action": "write_file", "parameters": {
        "path": r"%USERPROFILE%\Desktop\fib.py", "content": "print(1)"}}])
    got = acts[0]["parameters"]["path"]
    t.check("%USERPROFILE% expanded", "%" not in got and got.endswith("fib.py"), got)
    t.check("content untouched", acts[0]["parameters"]["content"] == "print(1)")
    acts = L._resolve_paths([{"action": "write_file", "parameters": {
        "path": "report_100%_done.txt", "content": "50% off"}}])
    t.check("bare percent survives", acts[0]["parameters"]["path"] == "report_100%_done.txt")
    t.check("percent in content survives", acts[0]["parameters"]["content"] == "50% off")
    acts = L._resolve_paths([{"action": "write_file", "parameters": {"path": "DESKTOP_PATH/x.txt"}}])
    t.check("DESKTOP_PATH placeholder still works",
            "DESKTOP_PATH" not in acts[0]["parameters"]["path"])

    t.section("search snippets reach synthesis (bug #13)")
    results = [{"title": "Status of Python versions",
                "link": "https://devguide.python.org/versions/",
                "snippet": "Python 3.14.6 is the latest stable release."}]
    out = L._format_output(results, "search_web")
    t.check("snippet preserved", "3.14.6" in out, out[:120])
    t.check("title preserved", "Status of Python versions" in out)
    t.check("link preserved", "devguide.python.org" in out)
    t.check("snippet-less result still formats",
            "T" in L._format_output([{"title": "T", "link": "http://x"}], "search_web"))
    t.check("'body' key supported",
            "body text" in L._format_output(
                [{"title": "T", "url": "http://x", "body": "body text here"}], "search_web"))
    t.check("plain string list unaffected", L._format_output(["a", "b"]) == "• a\n• b")
