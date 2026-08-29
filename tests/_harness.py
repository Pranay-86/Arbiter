"""
Minimal test harness for Arbiter.

Deliberately not pytest: the project's dependency list is a feature, and
these suites need to run on a clean checkout with nothing installed.

Each suite is a plain module exposing `run(t)` where `t` is a `Checker`.
`tests/run_all.py` discovers and runs them.

`stub_heavy_deps()` fakes chromadb / sentence-transformers / requests and
friends so the agent modules import without the ML stack present. Tests
that need real behaviour from those libraries do not belong here.
"""

import sys
import types
import traceback

_HEAVY = ("chromadb", "sentence_transformers", "requests", "psutil",
          "pyautogui", "pyperclip", "bs4", "fitz", "networkx",
          "duckduckgo_search", "PIL", "plyer")


def stub_heavy_deps():
    """Install import stubs for optional/heavy third-party packages."""
    for name in _HEAVY:
        if name in sys.modules:
            continue
        mod = types.ModuleType(name)
        mod.__getattr__ = lambda n: type(n, (), {"__init__": lambda s, *a, **k: None})
        sys.modules[name] = mod
    sys.modules["chromadb"].PersistentClient = lambda *a, **k: None
    sys.modules["chromadb"].config = types.SimpleNamespace(
        Settings=lambda *a, **k: None)


class Checker:
    """Collects pass/fail results for one suite."""

    def __init__(self, name):
        self.name = name
        self.passed = 0
        self.failed = 0
        self.failures = []

    def check(self, label, condition, detail=""):
        if condition:
            self.passed += 1
        else:
            self.failed += 1
            self.failures.append((label, str(detail)[:200]))
        return bool(condition)

    def section(self, title):
        print(f"  -- {title}")

    def raises(self, label, fn, exc=Exception):
        try:
            fn()
        except exc:
            return self.check(label, True)
        except Exception as e:
            return self.check(label, False, f"wrong exception: {e!r}")
        return self.check(label, False, "no exception raised")


def run_suite(module, name):
    t = Checker(name)
    print(f"\n=== {name} ===")
    try:
        module.run(t)
    except Exception:
        t.failed += 1
        t.failures.append((f"{name} crashed", traceback.format_exc()[-400:]))
    status = "OK" if t.failed == 0 else "FAIL"
    print(f"  {t.passed} passed, {t.failed} failed  [{status}]")
    for label, detail in t.failures:
        print(f"    FAILED: {label}  {detail}")
    return t
