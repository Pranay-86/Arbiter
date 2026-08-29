"""
Run every Arbiter test suite.

    python tests/run_all.py            # all suites
    python tests/run_all.py parsing    # only suites whose name matches

Exit code 0 if everything passes, 1 otherwise -- safe for CI or a
pre-commit hook.
"""

import importlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _harness import run_suite, stub_heavy_deps       # noqa: E402

SUITES = [
    ("test_parsing",     "LLM output parsing, paths, formatting"),
    ("test_llm_router",  "LLM router: effort, timeout, overflow, failures"),
    ("test_planner",     "Planner fallback, task graph, validation"),
    ("test_tools",       "Tools: guard, run_python, write_file, routing"),
    ("test_policy_journal","Policy engine, filesystem jail, undo/rollback"),
    ("test_web_api",     "Web API: auth, policy, changes, undo"),
    ("test_integration", "Whole-stack boot and wiring"),
    ("test_curiosity",   "Background scheduler"),
    ("test_learning",    "Missions, link ingestion, world monitor"),
    ("test_notifications", "Completion notices and the Jarvis features"),
    ("test_eval_graders","Evaluation harness graders"),
]


def main():
    pattern = sys.argv[1].lower() if len(sys.argv) > 1 else ""
    stub_heavy_deps()

    total_pass = total_fail = 0
    for mod_name, desc in SUITES:
        if pattern and pattern not in mod_name.lower() and pattern not in desc.lower():
            continue
        module = importlib.import_module(mod_name)
        t = run_suite(module, desc)
        total_pass += t.passed
        total_fail += t.failed

    print("\n" + "=" * 62)
    print(f"TOTAL: {total_pass} passed, {total_fail} failed")
    print("=" * 62)
    return 1 if total_fail else 0


if __name__ == "__main__":
    sys.exit(main())
