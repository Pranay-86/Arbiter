"""
Deterministic policy engine — the software half of "software with AI assistance".

The design document's central thesis is that Arbiter behaves as *software
with AI assistance*, not *AI controlling software*. Until this module
existed that was aspirational: the LLM proposed an action, a validator
checked its shape, and the executor ran it. Nothing deterministic ever
decided whether the action was *permitted* — only whether it was
well-formed. A 2026-08-03 external review named this precisely: "the system
isn't software with AI assistance, it's an AI system that software tries to
keep on the rails."

This module is the rail. Every tool call passes through `PolicyEngine.check()`
before execution, and the decision is made from:

  - a static capability declaration per tool (data, not model output),
  - the configured execution mode,
  - a filesystem jail computed from configuration,

none of which the model can influence. The LLM proposes; the policy engine
disposes. A denial is not a suggestion the model can retry differently — the
executor never runs the call.

Execution modes
---------------
``autonomous``  Everything permitted subject to the jail and the blocklist.
                Default; preserves the project owner's standing decision that
                there is no confirmation gate.
``guarded``     As autonomous, but every mutating call must be journalled
                (undoable) or it is refused. Turns "the audit log is an
                epitaph" into "nothing happens that cannot be undone".
``dry_run``     Nothing executes. Every call returns a description of what
                *would* have happened. A preview, not a gate.
``readonly``    Only READ/NETWORK capabilities run; anything that mutates
                the machine is refused.
"""

import os
from pathlib import Path

from config.config_loader import cfg
from core.logger import get_logger

logger = get_logger("policy")

# ---------------------------------------------------------------------- #
#  Capabilities
# ---------------------------------------------------------------------- #

READ        = "read"         # observes state, changes nothing
NETWORK     = "network"      # reaches the internet, changes nothing locally
WRITE       = "write"        # creates or modifies files (reversible)
DESTRUCTIVE = "destructive"  # removes or overwrites data (reversible only if journalled)
EXECUTE     = "execute"      # runs arbitrary code or commands
CONTROL     = "control"      # drives the desktop (mouse, keyboard, apps)

# Static capability map. Anything absent is treated as EXECUTE (the most
# restrictive interpretation) so a newly added tool is contained by default
# rather than accidentally unrestricted.
#
# The fallback is a safety net, not a licence to leave tools unclassified:
# `tests/test_integration.py` asserts that EVERY registered tool appears
# here. That check was added after `list_changes` and `undo_changes` shipped
# unclassified -- the fallback quietly did the right thing, which is exactly
# why the drift went unnoticed.
TOOL_CAPABILITIES = {
    # read-only
    "read_file": READ, "list_files": READ, "search_files": READ,
    "search_knowledge": READ, "system_info": READ, "get_processes": READ,
    "get_active_window": READ, "get_env_vars": READ, "get_clipboard": READ,
    "take_screenshot": READ,
    # network, no local mutation
    "search_web": NETWORK, "search_arxiv": NETWORK, "search_youtube": NETWORK,
    "read_webpage": NETWORK, "open_url": NETWORK,
    # local writes (reversible)
    "write_file": WRITE, "append_file": WRITE, "create_folder": WRITE,
    "copy_file": WRITE, "download_file": WRITE, "download_paper": WRITE,
    "ingest_document": WRITE, "zip_files": WRITE, "set_clipboard": WRITE,
    # destructive
    "delete_file": DESTRUCTIVE, "move_file": DESTRUCTIVE,
    "kill_process": DESTRUCTIVE, "close_application": DESTRUCTIVE,
    # execution
    "run_command": EXECUTE, "run_python": EXECUTE,
    # desktop control
    "open_application": CONTROL, "open_file": CONTROL, "play_media": CONTROL,
    "mouse_click": CONTROL, "type_text": CONTROL, "notify": CONTROL,
    # journal / undo
    "list_changes": READ,      # reads the journal, changes nothing
    "undo_changes": WRITE,     # restores files from backups -- reversible by nature
    # background learning
    "recall_learned": READ,           # searches what has been learned
    "mission_status": READ,           # reports on missions
    "start_research_mission": WRITE,  # creates mission state on disk
    "watch_topic": WRITE,             # persists a standing interest
    "list_interests": READ,
}

# Capabilities that change the machine and therefore need journalling.
MUTATING = {WRITE, DESTRUCTIVE, EXECUTE}

# Parameters that carry a filesystem path, per tool.
_PATH_PARAMS = ("path", "destination", "source", "file", "folder", "output")

MODES = ("autonomous", "guarded", "dry_run", "readonly")


class PolicyDecision:
    """Result of a policy check. `allowed` is authoritative."""

    __slots__ = ("allowed", "reason", "capability", "requires_journal", "preview")

    def __init__(self, allowed, reason="", capability="", requires_journal=False,
                 preview=""):
        self.allowed = allowed
        self.reason = reason
        self.capability = capability
        self.requires_journal = requires_journal
        self.preview = preview

    def __repr__(self):
        return (f"PolicyDecision(allowed={self.allowed}, cap={self.capability!r}, "
                f"reason={self.reason!r})")


class PolicyEngine:

    def __init__(self, mode=None, write_roots=None):
        self.mode = (mode or cfg.get("policy.mode", "autonomous")).lower()
        if self.mode not in MODES:
            logger.warning("Unknown policy mode %r — falling back to autonomous",
                           self.mode)
            self.mode = "autonomous"
        self.jail_enabled = bool(cfg.get("policy.filesystem_jail", True))
        self.write_roots = [Path(p).expanduser().resolve()
                            for p in (write_roots or self._default_roots())]
        logger.info("PolicyEngine: mode=%s jail=%s roots=%d",
                    self.mode, self.jail_enabled, len(self.write_roots))

    # ------------------------------------------------------------------ #

    @staticmethod
    def _default_roots():
        configured = cfg.get("policy.write_roots", None)
        if configured:
            return configured
        home = Path.home()
        roots = [home / "Desktop", home / "Documents", home / "Downloads",
                 Path.cwd()]
        for extra in ("TEMP", "TMP", "TMPDIR"):
            if os.environ.get(extra):
                roots.append(Path(os.environ[extra]))
        return [str(r) for r in roots]

    def capability_of(self, tool_name):
        return TOOL_CAPABILITIES.get(tool_name, EXECUTE)

    # ------------------------------------------------------------------ #
    #  Filesystem jail
    # ------------------------------------------------------------------ #

    def _paths_in(self, parameters):
        found = []
        for key, value in (parameters or {}).items():
            if key in _PATH_PARAMS and isinstance(value, str) and value.strip():
                found.append(value)
        return found

    def path_allowed(self, raw_path):
        """True if `raw_path` sits inside a permitted write root."""
        if not self.jail_enabled:
            return True
        try:
            target = Path(raw_path).expanduser()
            if not target.is_absolute():
                target = (Path.cwd() / target)
            # resolve() without strict so non-existent targets still normalise;
            # this is what stops "C:/Users/me/Desktop/../../../Windows/x" escaping.
            target = target.resolve()
        except Exception:
            return False
        for root in self.write_roots:
            try:
                if target == root or root in target.parents:
                    return True
            except Exception:
                continue
        return False

    # ------------------------------------------------------------------ #
    #  The check
    # ------------------------------------------------------------------ #

    def check(self, tool_name, parameters):
        cap = self.capability_of(tool_name)
        params = parameters or {}

        # final_answer is control flow, never a tool call.
        if tool_name == "final_answer":
            return PolicyDecision(True, capability=READ)

        if self.mode == "readonly" and cap not in (READ, NETWORK):
            return PolicyDecision(
                False, f"policy mode 'readonly' forbids {cap} operations",
                capability=cap)

        # Jail applies to anything touching the filesystem, in every mode
        # except when explicitly disabled.
        if cap in (WRITE, DESTRUCTIVE):
            for raw in self._paths_in(params):
                if not self.path_allowed(raw):
                    return PolicyDecision(
                        False,
                        f"path '{raw}' is outside the permitted write roots "
                        f"({', '.join(str(r) for r in self.write_roots)})",
                        capability=cap)

        if self.mode == "dry_run":
            return PolicyDecision(
                False, "dry-run: nothing was executed", capability=cap,
                preview=self.describe(tool_name, params))

        requires_journal = self.mode == "guarded" and cap in MUTATING
        return PolicyDecision(True, capability=cap,
                              requires_journal=requires_journal)

    # ------------------------------------------------------------------ #
    #  Human-readable preview (used by dry-run and by the GUI)
    # ------------------------------------------------------------------ #

    @staticmethod
    def describe(tool_name, parameters):
        p = parameters or {}
        path = p.get("path", "")
        if tool_name == "write_file":
            size = len(str(p.get("content", "")))
            exists = ""
            try:
                exists = " (OVERWRITES existing file)" if Path(path).exists() else " (new file)"
            except Exception:
                pass
            return f"write {size} bytes to {path}{exists}"
        if tool_name == "append_file":
            return f"append {len(str(p.get('content', '')))} bytes to {path}"
        if tool_name == "delete_file":
            return f"DELETE {path}"
        if tool_name == "move_file":
            return f"move {p.get('source', path)} -> {p.get('destination', '?')}"
        if tool_name == "copy_file":
            return f"copy {p.get('source', path)} -> {p.get('destination', '?')}"
        if tool_name == "create_folder":
            return f"create folder {path}"
        if tool_name == "run_command":
            return f"run shell command: {p.get('command', '')}"
        if tool_name == "run_python":
            code = str(p.get("code", ""))
            first = code.strip().splitlines()[0] if code.strip() else ""
            return f"execute {len(code)} chars of Python (starts: {first[:60]!r})"
        if tool_name == "open_application":
            return f"launch application {p.get('app', '')}"
        if tool_name == "kill_process":
            return f"KILL process {p.get('pid', p.get('name', ''))}"
        if tool_name in ("search_web", "search_arxiv", "search_youtube"):
            return f"{tool_name}: {p.get('query', '')}"
        rendered = ", ".join(f"{k}={str(v)[:60]!r}" for k, v in p.items())
        return f"{tool_name}({rendered})"


_engine = None


def get_policy():
    """Process-wide policy engine."""
    global _engine
    if _engine is None:
        _engine = PolicyEngine()
    return _engine


def set_policy(engine):
    """Replace the process-wide engine (used by --dry-run and by tests)."""
    global _engine
    _engine = engine
    return _engine
