"""
Policy engine and transaction journal.

These cover the architectural claims from the 2026-08-03 external review:
"the deterministic core is an illusion", "no rollback, no undo, no dry-run,
no simulation", "the audit trail is an epitaph, not a safety net", and
"blocklists are a false sense of security".
"""

import os
import shutil
import sys
import tempfile
from pathlib import Path


def run(t):
    from core.policy import (PolicyEngine, READ, WRITE, DESTRUCTIVE, EXECUTE,
                             NETWORK, CONTROL, TOOL_CAPABILITIES)
    from core import journal

    from config.config_loader import cfg

    sandbox = Path(tempfile.mkdtemp())
    outside = Path(tempfile.mkdtemp())
    # Point the journal at a real local directory. The config loader is a
    # singleton read at import time, so the env override needs an explicit
    # reload to take effect -- and the dev sandbox's mounted filesystem
    # cannot host a SQLite database at all.
    os.environ["ARBITER__LOGGING__LOG_DIR"] = str(sandbox / "logs")
    cfg.reload()
    journal._initialized = False

    t.section("capabilities are declared data, not model output")
    eng = PolicyEngine(mode="autonomous", write_roots=[str(sandbox)])
    t.check("read tool classified read", eng.capability_of("read_file") == READ)
    t.check("write tool classified write", eng.capability_of("write_file") == WRITE)
    t.check("delete classified destructive", eng.capability_of("delete_file") == DESTRUCTIVE)
    t.check("run_command classified execute", eng.capability_of("run_command") == EXECUTE)
    t.check("search classified network", eng.capability_of("search_web") == NETWORK)
    t.check("unknown tool defaults to most restrictive",
            eng.capability_of("some_new_tool_nobody_declared") == EXECUTE)
    t.check("every registered tool is classified",
            len(TOOL_CAPABILITIES) >= 30, len(TOOL_CAPABILITIES))

    t.section("filesystem jail refuses writes outside permitted roots")
    ok = eng.check("write_file", {"path": str(sandbox / "a.txt"), "content": "x"})
    t.check("inside the jail is allowed", ok.allowed, ok.reason)
    bad = eng.check("write_file", {"path": str(outside / "a.txt"), "content": "x"})
    t.check("outside the jail is refused", not bad.allowed, bad.reason)
    t.check("refusal explains itself", "outside the permitted write roots" in bad.reason)
    escape = eng.check("write_file",
                       {"path": str(sandbox / ".." / ".." / "etc" / "passwd"), "content": "x"})
    t.check("path traversal cannot escape the jail", not escape.allowed, escape.reason)
    t.check("delete outside the jail is refused",
            not eng.check("delete_file", {"path": str(outside / "x")}).allowed)
    t.check("reading outside the jail is still allowed",
            eng.check("read_file", {"path": str(outside / "x")}).allowed)

    t.section("execution modes")
    ro = PolicyEngine(mode="readonly", write_roots=[str(sandbox)])
    t.check("readonly permits read", ro.check("read_file", {"path": "x"}).allowed)
    t.check("readonly permits search", ro.check("search_web", {"query": "x"}).allowed)
    t.check("readonly refuses write",
            not ro.check("write_file", {"path": str(sandbox / "a"), "content": "x"}).allowed)
    t.check("readonly refuses run_command",
            not ro.check("run_command", {"command": "echo hi"}).allowed)

    dry = PolicyEngine(mode="dry_run", write_roots=[str(sandbox)])
    d = dry.check("write_file", {"path": str(sandbox / "a.txt"), "content": "hello"})
    t.check("dry-run does not allow execution", not d.allowed)
    t.check("dry-run returns a preview", bool(d.preview), d.preview)
    t.check("preview names the file", "a.txt" in d.preview, d.preview)
    d2 = dry.check("run_command", {"command": "format c:"})
    t.check("dry-run previews commands too", "format c:" in d2.preview, d2.preview)

    guarded = PolicyEngine(mode="guarded", write_roots=[str(sandbox)])
    g = guarded.check("write_file", {"path": str(sandbox / "a.txt"), "content": "x"})
    t.check("guarded allows reversible writes", g.allowed)
    t.check("guarded flags them for journalling", g.requires_journal)

    t.section("previews describe real consequences")
    (sandbox / "existing.txt").write_text("old", encoding="utf-8")
    p1 = PolicyEngine.describe("write_file", {"path": str(sandbox / "existing.txt"),
                                              "content": "new"})
    t.check("overwrite is called out", "OVERWRITES" in p1, p1)
    p2 = PolicyEngine.describe("write_file", {"path": str(sandbox / "brand_new.txt"),
                                              "content": "new"})
    t.check("new file is called out", "new file" in p2, p2)
    t.check("delete preview is loud",
            "DELETE" in PolicyEngine.describe("delete_file", {"path": "x"}))

    t.section("journal: overwriting a file is reversible")
    target = sandbox / "notes.txt"
    target.write_text("ORIGINAL CONTENT", encoding="utf-8")
    inv, rev = journal.plan_inverse("write_file", {"path": str(target)})
    t.check("inverse planned before the change", inv is not None and rev)
    target.write_text("CLOBBERED", encoding="utf-8")           # simulate the tool
    journal.record("write_file", {"path": str(target)}, inv, rev, task_id="T1")
    t.check("file really was clobbered", target.read_text() == "CLOBBERED")
    res = journal.undo(count=1)
    t.check("undo reported success", len(res["undone"]) == 1, res)
    t.check("ORIGINAL CONTENT restored", target.read_text() == "ORIGINAL CONTENT",
            target.read_text())

    t.section("journal: creating a file is reversible")
    fresh = sandbox / "created.txt"
    inv, rev = journal.plan_inverse("write_file", {"path": str(fresh)})
    fresh.write_text("new file", encoding="utf-8")
    journal.record("write_file", {"path": str(fresh)}, inv, rev, task_id="T2")
    t.check("file exists after write", fresh.exists())
    journal.undo(count=1)
    t.check("undo removed the created file", not fresh.exists())

    t.section("journal: deleting a file is reversible")
    doomed = sandbox / "doomed.txt"
    doomed.write_text("PLEASE DO NOT LOSE ME", encoding="utf-8")
    inv, rev = journal.plan_inverse("delete_file", {"path": str(doomed)})
    doomed.unlink()
    journal.record("delete_file", {"path": str(doomed)}, inv, rev, task_id="T3")
    t.check("file really was deleted", not doomed.exists())
    journal.undo(count=1)
    t.check("deleted file came back", doomed.exists())
    t.check("contents intact", doomed.read_text() == "PLEASE DO NOT LOSE ME")

    t.section("journal: deleting a folder tree is reversible")
    tree = sandbox / "project"
    (tree / "sub").mkdir(parents=True)
    (tree / "sub" / "deep.txt").write_text("deep data", encoding="utf-8")
    inv, rev = journal.plan_inverse("delete_file", {"path": str(tree)})
    shutil.rmtree(str(tree))
    journal.record("delete_file", {"path": str(tree)}, inv, rev, task_id="T4")
    t.check("tree really was removed", not tree.exists())
    journal.undo(count=1)
    t.check("tree restored", (tree / "sub" / "deep.txt").exists())
    t.check("deep contents intact",
            (tree / "sub" / "deep.txt").read_text() == "deep data")

    t.section("journal: append is reversible")
    log = sandbox / "log.txt"
    log.write_text("line1\n", encoding="utf-8")
    inv, rev = journal.plan_inverse("append_file", {"path": str(log)})
    with open(log, "a", encoding="utf-8") as fh:
        fh.write("line2\nline3\n")
    journal.record("append_file", {"path": str(log)}, inv, rev, task_id="T5")
    journal.undo(count=1)
    t.check("append truncated back", log.read_text() == "line1\n", repr(log.read_text()))

    t.section("journal: whole-task rollback")
    a, b, c = sandbox / "t1.txt", sandbox / "t2.txt", sandbox / "t3.txt"
    for f in (a, b, c):
        inv, rev = journal.plan_inverse("write_file", {"path": str(f)})
        f.write_text("task output", encoding="utf-8")
        journal.record("write_file", {"path": str(f)}, inv, rev, task_id="BIGTASK")
    t.check("all three created", all(f.exists() for f in (a, b, c)))
    res = journal.undo(task_id="BIGTASK")
    t.check("all three undone in one call", len(res["undone"]) == 3, res)
    t.check("none remain", not any(f.exists() for f in (a, b, c)))

    t.section("journal is honest about what it cannot reverse")
    inv, rev = journal.plan_inverse("run_command", {"command": "echo hi"})
    t.check("run_command marked irreversible", not rev)
    journal.record("run_command", {"command": "echo hi"}, inv, rev, task_id="T6")
    res = journal.undo(count=1)
    t.check("undo skips it rather than lying", len(res["skipped"]) == 1, res)
    t.check("skip explains why", "irreversible" in res["skipped"][0]["why"])

    t.section("journal survives restart and is queryable")
    journal._initialized = False
    entries = journal.recent(limit=100)
    t.check("entries persisted to disk", len(entries) > 5, len(entries))
    t.check("entries record reversibility", any(e["reversible"] for e in entries))
    t.check("undone entries are marked", any(e["undone"] for e in entries))
    t.check("nothing left to undo returns cleanly",
            isinstance(journal.undo(count=1), dict))

    t.section("OS-level containment (core/sandbox.py)")
    import subprocess as _sp
    from core import sandbox as sbx

    r = sbx.run_contained([sys.executable, "-c", "print('contained')"], timeout=20)
    t.check("normal command still works",
            r.returncode == 0 and "contained" in (r.stdout or ""), r)

    # Memory cap: try to allocate far more than the configured limit.
    r = sbx.run_contained(
        [sys.executable, "-c", "x = bytearray(8*1024*1024*1024)"], timeout=30)
    t.check("memory cap kills a runaway allocation", r.returncode != 0, r.returncode)

    # Timeout must kill descendants, not orphan them.
    if os.name != "nt":
        killed = False
        try:
            sbx.run_contained(["bash", "-c", "sleep 120 & sleep 120"], timeout=3)
        except _sp.TimeoutExpired:
            killed = True
        t.check("timeout raises and kills the process group", killed)

    t.section("environment scrubbing")
    os.environ["ARBITER_TEST_API_KEY"] = "super-secret"
    os.environ["ARBITER_TEST_TOKEN"] = "also-secret"
    os.environ["ARBITER_TEST_PASSWORD"] = "hunter2"
    os.environ["ARBITER_TEST_HARMLESS"] = "fine"
    env = sbx.scrub_environment()
    t.check("API key removed", "ARBITER_TEST_API_KEY" not in env)
    t.check("token removed", "ARBITER_TEST_TOKEN" not in env)
    t.check("password removed", "ARBITER_TEST_PASSWORD" not in env)
    t.check("harmless variable kept", env.get("ARBITER_TEST_HARMLESS") == "fine")
    t.check("PATH survives", "PATH" in env or "Path" in env)
    r = sbx.run_contained(
        [sys.executable, "-c",
         "import os; print(os.environ.get('ARBITER_TEST_API_KEY', 'ABSENT'))"],
        timeout=20)
    t.check("child cannot read the secret", "ABSENT" in (r.stdout or ""), r.stdout)
    for k in ("ARBITER_TEST_API_KEY", "ARBITER_TEST_TOKEN",
              "ARBITER_TEST_PASSWORD", "ARBITER_TEST_HARMLESS"):
        os.environ.pop(k, None)

    t.section("containment is described honestly")
    desc = sbx.describe()
    t.check("reports its mechanism", desc["mechanism"] in
            ("windows_job_object", "posix_rlimits"), desc)
    t.check("declares what it contains", "memory" in desc["contains"])
    t.check("declares what it does NOT contain",
            "network access" in desc["does_not_contain"], desc)
    t.check("does not claim to jail absolute paths",
            any("absolute" in x for x in desc["does_not_contain"]), desc)

    t.section("ToolExecutor enforces policy — the tool is never reached")
    from tools.executor import ToolExecutor

    class _Spy:
        name = "write_file"
        parameters = {"path": "string", "content": "string"}
        called = 0

        def execute(self, **kw):
            _Spy.called += 1
            Path(kw["path"]).write_text(kw["content"], encoding="utf-8")
            return {"status": "written", "path": kw["path"]}

    class _Reg:
        def __init__(self, tool): self.tool = tool
        def get_tool(self, name): return self.tool if name == "write_file" else None

    spy = _Spy()
    victim = sandbox / "enforced.txt"

    # readonly: refused, and the tool must NOT have been invoked
    ex = ToolExecutor(_Reg(spy), policy=PolicyEngine(mode="readonly",
                                                     write_roots=[str(sandbox)]))
    before = _Spy.called
    res = ex.execute("write_file", {"path": str(victim), "content": "x"})
    t.check("readonly refuses the call", res["status"] == "error", res)
    t.check("refusal names the policy", "Refused by policy" in (res["error"] or ""))
    t.check("the tool was never invoked", _Spy.called == before)
    t.check("no file was created", not victim.exists())

    # jail: refused for a path outside the roots
    ex = ToolExecutor(_Reg(spy), policy=PolicyEngine(mode="autonomous",
                                                     write_roots=[str(sandbox)]))
    before = _Spy.called
    res = ex.execute("write_file", {"path": str(outside / "escape.txt"), "content": "x"})
    t.check("jail refuses an outside path", res["status"] == "error", res)
    t.check("tool not invoked for jailed path", _Spy.called == before)

    # dry_run: previewed, not executed
    ex = ToolExecutor(_Reg(spy), policy=PolicyEngine(mode="dry_run",
                                                     write_roots=[str(sandbox)]))
    before = _Spy.called
    res = ex.execute("write_file", {"path": str(victim), "content": "hello"})
    t.check("dry-run reports dry_run status", res["status"] == "dry_run", res)
    t.check("dry-run returns a preview", "preview" in (res["data"] or {}))
    t.check("dry-run did not invoke the tool", _Spy.called == before)
    t.check("dry-run created no file", not victim.exists())

    # autonomous inside the jail: runs, and is journalled for undo
    ex = ToolExecutor(_Reg(spy), policy=PolicyEngine(mode="autonomous",
                                                     write_roots=[str(sandbox)]))
    ex.task_id = "EXEC1"
    before = _Spy.called
    res = ex.execute("write_file", {"path": str(victim), "content": "real write"})
    t.check("permitted call executes", res["status"] == "success", res)
    t.check("tool actually invoked", _Spy.called == before + 1)
    t.check("file written", victim.exists() and victim.read_text() == "real write")
    t.check("journalled under the task id",
            any(e["task_id"] == "EXEC1" for e in journal.recent(limit=20)))
    journal.undo(task_id="EXEC1")
    t.check("executor-made change is undoable", not victim.exists())

    for d_ in (sandbox, outside):
        shutil.rmtree(str(d_), ignore_errors=True)
    os.environ.pop("ARBITER__LOGGING__LOG_DIR", None)
    cfg.reload()
    journal._initialized = False
