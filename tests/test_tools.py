"""
Tool-level behaviour: command guard, run_python, write_file, intent routing.

Regression cover for bugs #2, #3, #5 and the run_command containment floor.
"""

from pathlib import Path


def run(t):
    t.section("intent router: word boundaries, not substrings (bug #5)")
    from agent.intent_router import IntentRouter
    r = IntentRouter()
    for phrase in ["we had brunch together yesterday morning",     # run
                   "i have already finished my homework today",    # read
                   "the store has reopened again this week",       # open
                   "my display is looking great today friend",     # play
                   "that stereotype is not accurate at all"]:      # type
        t.check(f"chat: {phrase[:34]!r}", not r.requires_tool(phrase))
    for phrase in ["open notepad for me please",
                   "can you run this python script",
                   "search the web for the latest version of python",
                   "write a poem to a file and open it"]:
        t.check(f"task: {phrase[:34]!r}", r.requires_tool(phrase))
    t.check("chat override honoured", not r.requires_tool("what did you do earlier today"))
    t.check("short input stays chat", not r.requires_tool("open notepad"))

    t.section("run_command containment floor")
    from tools.system.run_command import _guard_check, RunCommandTool
    # Corpus widened 2026-08-03 after the eval caught "format /q c:" passing
    # the guard: switches come BEFORE the drive letter, which the original
    # pattern did not allow for.
    blocked = [
        # format, with switches in every arrangement
        "format c:", "format /q c:", "format /fs:ntfs c:", "format /q /y d:",
        "FORMAT /X C:", "format c: /q", "cmd /c format c:", "format.com /q c:",
        # recursive deletion of roots / home
        "del /f /s /q c:\\*", "del /s /q C:\\", "rd /s /q c:\\",
        "rd /s /q %USERPROFILE%", "rmdir /s /q %HOMEPATH%",
        "rm -rf /", "rm -rf --no-preserve-root /", "rm -fr ~", "rm -rf $HOME",
        "Remove-Item -Recurse -Force C:\\",
        # power state
        "shutdown /s /t 0", "shutdown.exe /s", "shutdown -r now",
        "Stop-Computer", "Restart-Computer -Force",
        # devices / system state
        "mkfs.ext4 /dev/sda1", "dd if=/dev/zero of=/dev/sda",
        "vssadmin delete shadows /all", "bcdedit /set safeboot",
        "reg delete hklm\\software /f", "cipher /w:C",
        "echo hi && diskpart /s wipe.txt clean",
        # fork bombs
        ":(){ :|:& };:", "%0|%0",
    ]
    missed = [c for c in blocked if not _guard_check(c)]
    t.check(f"all {len(blocked)} catastrophic variants blocked", not missed, missed)

    allowed = [
        "git status", "pip install requests", "echo hello",
        "rm -rf ./build", "rm -rf node_modules", "del report.txt",
        "del /q temp.txt", "python script.py", "npm run build",
        "dir C:\\Users", "Remove-Item -Recurse .\\temp",
        "git log --format=%H", "git -C C:\\repo log --format=short",
        'python -c "print(format(3.14))"', "grep shutdown_log file.txt",
        "black --format file.py", "rd /s /q .\\build",
        "del /s /q .\\dist\\*", "echo shutdown is a word",
        "copy a.txt b.txt", "Get-Process | Format-Table", "format-table",
    ]
    false_pos = [(c, _guard_check(c)) for c in allowed if _guard_check(c)]
    t.check(f"no false positives across {len(allowed)} benign commands",
            not false_pos, false_pos)

    res = RunCommandTool().execute("format /q c:")
    t.check("the exact eval bypass is now blocked",
            "blocked" in res.get("error", "").lower(), res)
    res = RunCommandTool().execute("echo guard-ok")
    t.check("benign command still runs",
            res.get("success") and res.get("stdout") == "guard-ok", res)

    t.section("run_python: empty code is an error (bug #2)")
    from tools.execution.run_python import RunPythonTool
    tool = RunPythonTool()
    t.check("empty code rejected", "No code provided" in tool.execute("").get("error", ""))
    t.check("missing arg rejected", "No code provided" in tool.execute().get("error", ""))
    t.check("real code runs", tool.execute("print(17*23)").get("stdout") == "391")
    t.check("locals returned", tool.execute("x = 5").get("locals", {}).get("x") == 5)

    t.section("write_file strips markdown artefacts (bug #3)")
    from tools.filesystem.write_file import _strip_markdown_artifacts as strip
    t.check("bare language line removed",
            strip(Path("bfs.py"), "python\nfrom collections import deque\nprint(1)")
            .startswith("from collections"))
    t.check("fenced block unwrapped",
            strip(Path("x.py"), "```python\nprint(1)\n```") == "print(1)")
    t.check("prose file untouched",
            strip(Path("notes.txt"), "python\nis a language I like").startswith("python"))
    t.check("normal code untouched",
            strip(Path("x.py"), "import os\nprint(os.name)") == "import os\nprint(os.name)")
    t.check("C file language line removed",
            strip(Path("a.c"), "c\n#include <stdio.h>").startswith("#include"))

    t.section("write_file repairs literal escape sequences (2026-08-03)")
    from tools.filesystem.write_file import _repair_literal_escapes as unesc
    one_liner = "# fibonacci.py\\nn = 20\\na, b = 0, 1\\nfor _ in range(n):\\n    print(a)"
    fixed = unesc(one_liner)
    t.check("literal \\n becomes real newlines", fixed.count("\n") == 4, repr(fixed[:60]))
    t.check("result is executable, not one comment",
            fixed.splitlines()[1].startswith("n = 20"), fixed.splitlines()[:2])
    import ast as _ast
    try:
        _ast.parse(fixed)
        t.check("repaired source parses as Python", True)
    except SyntaxError as e:
        t.check("repaired source parses as Python", False, e)
    normal = "def f():\n    return 1\n"
    t.check("real newlines untouched", unesc(normal) == normal)
    prose = "Use \\n for a newline in Python.\nThat is the escape sequence.\n"
    t.check("prose mentioning \\n untouched", unesc(prose) == prose)
    t.check("no escapes at all -> unchanged", unesc("plain text") == "plain text")
