"""
Tool execution — the single choke point where the LLM's proposal meets
deterministic software.

Order of operations, and none of it is negotiable by the model:

    1. PolicyEngine.check()   -- may refuse outright (mode, capability, jail)
    2. journal.plan_inverse() -- capture how to undo this, BEFORE it happens
    3. tool.execute()         -- the only place a tool actually runs
    4. journal.record()       -- persist the undo record
    5. audit.record_tool_call() -- persist the forensic record

A refusal at step 1 is final: `execute()` returns an error dict and the tool
is never called. That is what makes "software with AI assistance" a
description of the code rather than an aspiration.
"""

from core.logger import get_logger, log_step
from core.audit import record_tool_call
from core import journal
from core.policy import get_policy, MUTATING

logger = get_logger("tool_executor")


class ToolExecutor:
    """Executes a named tool from the registry and normalises its output."""

    def __init__(self, registry, policy=None):
        self.registry = registry
        self.policy = policy or get_policy()
        self._step = 0
        self.task_id = ""          # set by AgentLoop so undo can target a task

    def execute(self, tool_name: str, parameters: dict) -> dict:
        parameters = parameters or {}
        tool = self.registry.get_tool(tool_name)

        if not tool:
            return self._err(tool_name, parameters,
                             f"Tool '{tool_name}' not found in registry.")

        # ---- 1. deterministic policy decision -------------------------- #
        decision = self.policy.check(tool_name, parameters)
        if not decision.allowed:
            if decision.preview:                      # dry-run
                logger.info("DRY-RUN %s: %s", tool_name, decision.preview)
                record_tool_call(tool_name, parameters, status="dry_run",
                                 error=None, result={"preview": decision.preview})
                return {"tool": tool_name, "status": "dry_run",
                        "data": {"preview": decision.preview,
                                 "note": "dry-run mode: nothing was executed"},
                        "error": None}
            logger.warning("POLICY DENIED %s: %s", tool_name, decision.reason)
            return self._err(tool_name, parameters,
                             f"Refused by policy: {decision.reason}")

        # ---- 2. capture the inverse before anything changes ------------ #
        inverse, reversible = (None, True)
        capability = decision.capability
        if capability in MUTATING:
            inverse, reversible = journal.plan_inverse(tool_name, parameters)
            if decision.requires_journal and not reversible:
                return self._err(
                    tool_name, parameters,
                    "Refused by policy: mode 'guarded' requires every change to "
                    f"be undoable, and {tool_name} cannot be reversed.")

        # ---- 3. run it ------------------------------------------------- #
        try:
            result = tool.execute(**parameters)
        except TypeError as exc:
            return self._err(tool_name, parameters, f"Parameter error: {exc}")
        except Exception as exc:
            logger.exception("Tool '%s' raised an exception.", tool_name)
            return self._err(tool_name, parameters, str(exc))

        if result is None:
            return self._err(tool_name, parameters, "Tool returned None.")
        if isinstance(result, dict) and result.get("error"):
            return self._err(tool_name, parameters, result["error"])
        if result in ([], ""):
            return self._err(tool_name, parameters, "Tool returned empty result.")

        # ---- 4/5. record for undo, then for audit ---------------------- #
        if capability in MUTATING:
            journal.record(tool_name, parameters, inverse, reversible,
                           task_id=self.task_id, result=result)

        self._step += 1
        log_step(logger, self._step, tool_name, parameters, result)
        record_tool_call(tool_name, parameters, status="success", result=result)
        return {"tool": tool_name, "status": "success", "data": result, "error": None}

    @staticmethod
    def _err(tool_name: str, parameters: dict, message: str) -> dict:
        logger.error("Tool error [%s]: %s", tool_name, message)
        record_tool_call(tool_name, parameters, status="error", error=message)
        return {"tool": tool_name, "status": "error", "data": None, "error": message}
