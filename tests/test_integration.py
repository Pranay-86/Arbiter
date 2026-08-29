"""
Whole-stack integration: does Arbiter actually boot, and is it wired up?

Every other suite works against stubs, which is right for unit tests and
blind to wiring errors. This one builds the real registry, the real policy
engine and the real executor, and asserts the pieces are connected — the
class of failure where each part is individually correct and the assembly
is broken.
"""

from pathlib import Path


def run(t):
    from tools.registry import ToolRegistry
    from tools.loader import load_tools
    from tools.executor import ToolExecutor
    from core.policy import (get_policy, PolicyEngine, TOOL_CAPABILITIES,
                             READ, NETWORK, WRITE, DESTRUCTIVE, EXECUTE, CONTROL)

    t.section("the real stack boots")
    registry = ToolRegistry()
    load_tools(registry)
    names = sorted(registry.list_tools())
    t.check("tools auto-discovered", len(names) >= 35, len(names))
    t.check("core tools present",
            {"write_file", "read_file", "run_command", "search_web"} <= set(names))
    t.check("journal tools registered",
            {"list_changes", "undo_changes"} <= set(names), names)

    t.section("every tool has a declared capability")
    # The EXECUTE fallback is a safety net, not a licence for drift: it
    # silently absorbed `list_changes`/`undo_changes` when they shipped
    # unclassified, so nothing complained. This check makes drift loud.
    unclassified = [n for n in names if n not in TOOL_CAPABILITIES]
    t.check("no tool relies on the restrictive fallback",
            not unclassified, f"unclassified: {unclassified}")
    valid = {READ, NETWORK, WRITE, DESTRUCTIVE, EXECUTE, CONTROL}
    bad = {k: v for k, v in TOOL_CAPABILITIES.items() if v not in valid}
    t.check("all declared capabilities are valid values", not bad, bad)
    t.check("read-only tools are not classified as mutating",
            TOOL_CAPABILITIES["list_changes"] == READ)

    t.section("executor is wired to the policy engine")
    executor = ToolExecutor(registry)
    t.check("executor has a policy", executor.policy is not None)
    t.check("executor exposes a task id for rollback", hasattr(executor, "task_id"))

    # A readonly policy must refuse a real registered tool, end to end.
    ro = ToolExecutor(registry, policy=PolicyEngine(mode="readonly"))
    result = ro.execute("write_file", {"path": "boot_test.txt", "content": "x"})
    t.check("readonly refuses a real write through the real executor",
            result["status"] == "error", result)
    t.check("refusal cites policy", "Refused by policy" in (result.get("error") or ""))
    t.check("no file was created", not Path("boot_test.txt").exists())

    # Dry-run must preview a real tool without running it.
    dry = ToolExecutor(registry, policy=PolicyEngine(mode="dry_run"))
    result = dry.execute("write_file", {"path": "boot_test2.txt", "content": "x"})
    t.check("dry-run reports dry_run", result["status"] == "dry_run", result)
    t.check("dry-run produced a preview", "preview" in (result.get("data") or {}))
    t.check("dry-run created nothing", not Path("boot_test2.txt").exists())

    t.section("entry points import cleanly")
    import importlib
    for module in ("main", "main_gui", "eval_model", "cleanup_legacy"):
        try:
            importlib.import_module(module)
            t.check(f"{module} imports", True)
        except Exception as exc:
            t.check(f"{module} imports", False, f"{type(exc).__name__}: {exc}")

    t.section("Phase 7 modules are live")
    for live in ("core.scheduler", "agent.curiosity_engine",
                 "agent.curiosity_runtime"):
        try:
            importlib.import_module(live)
            t.check(f"{live} imports", True)
        except Exception as exc:
            t.check(f"{live} imports", False, f"{type(exc).__name__}: {exc}")

    t.section("retired modules stay unreachable")
    # NOTE: core.scheduler was on this list until 2026-08-03. Phase 7 needed
    # it, so it was rewritten (the legacy one blocked its thread forever and
    # could not be stopped) and moved back into service. This test caught the
    # inconsistency the moment the rewrite landed, which is the point of it.
    for dead in ("agent.emotion_engine", "agent.goal_generator",
                 "interface.gui_interface", "agent.tool_prompt_builder"):
        try:
            importlib.import_module(dead)
            t.check(f"{dead} refuses import", False, "it imported successfully")
        except ImportError:
            t.check(f"{dead} refuses import", True)
        except Exception as exc:
            t.check(f"{dead} refuses import", False, f"unexpected: {exc!r}")
