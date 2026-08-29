"""
Explicit dependency-aware task list, matching the design doc's Task object:

    Task
    - id
    - description
    - status
    - dependencies
    - result

Built from the Reasoner's `tool_sequence` hint (a flat list of tool names).
That hint is currently always a linear chain — the doc's own worked example
(search_papers -> download_papers -> extract_text -> summarize_papers ->
generate_report) is linear too, and today's Reasoner only ever emits an
ordered list, not a real dependency graph. The data structure itself
supports arbitrary dependencies (fan-in/fan-out) so it doesn't need to
change shape if the planner gets smarter later — callers should use
`dependencies` / `get_ready_tasks()` rather than assuming list order.

This replaces bookkeeping that used to live only as an implicit flat
`tool_history` list on TaskState with something that actually tracks
per-step status and lets the planner see what's next/blocked.
"""

from dataclasses import dataclass, field
from typing import Any, List, Optional


@dataclass
class Task:
    id: int
    description: str                       # tool name / step description
    status: str = "pending"                # pending | running | complete | failed | skipped
    dependencies: List[int] = field(default_factory=list)
    result: Any = None


class TaskGraph:

    def __init__(self):
        self.tasks: List[Task] = []

    @classmethod
    def from_tool_sequence(cls, tool_sequence: List[str]) -> "TaskGraph":
        graph = cls()
        for i, tool_name in enumerate(tool_sequence or []):
            deps = [i - 1] if i > 0 else []
            graph.tasks.append(Task(id=i, description=tool_name, dependencies=deps))
        return graph

    def get_task(self, task_id: int) -> Optional[Task]:
        return next((t for t in self.tasks if t.id == task_id), None)

    def get_ready_tasks(self) -> List[Task]:
        """Pending tasks whose dependencies are all complete (or skipped)."""
        done_ids = {t.id for t in self.tasks if t.status in ("complete", "skipped")}
        return [
            t for t in self.tasks
            if t.status == "pending" and all(d in done_ids for d in t.dependencies)
        ]

    def next_ready_task(self) -> Optional[Task]:
        ready = self.get_ready_tasks()
        return ready[0] if ready else None

    def mark(self, task_id: int, status: str, result: Any = None):
        task = self.get_task(task_id)
        if task:
            task.status = status
            task.result = result

    # Tools that satisfy the same planned step. The planner legitimately
    # swaps within these groups based on observations (running a saved
    # script via run_command instead of run_python, say), and that
    # shouldn't look like a deviation.
    _EQUIVALENT = [
        {"run_python", "run_command"},
        {"open_file", "open_application", "open_url"},
        {"write_file", "append_file"},
        {"search_web", "search_arxiv", "search_youtube", "search_knowledge"},
        {"read_file", "read_webpage"},
        {"download_file", "download_paper"},
    ]

    @classmethod
    def _equivalent(cls, a: str, b: str) -> bool:
        return any(a in group and b in group for group in cls._EQUIVALENT)

    def mark_next_matching(self, tool_name: str, status: str, result: Any = None) -> Optional[Task]:
        """
        Reconcile a just-executed tool call against the plan.

        Matches by exact tool name first, then by equivalence group. An
        unrelated tool no longer consumes a planned step: this previously
        marked `ready[0]` regardless of name, so one bogus planner call
        (the 2026-08-01 eval saw `search_arxiv` proposed during "write a
        fibonacci script") silently completed the pending `run_command`
        step, the graph reported done, and the task ended having never run
        the script. Returning None instead leaves the step pending, so the
        planner gets it back as a hint on the next turn; `max_steps` still
        bounds the loop if it genuinely can't proceed.
        """
        ready = self.get_ready_tasks()
        for t in ready:
            if t.description == tool_name:
                self.mark(t.id, status, result)
                return t
        for t in ready:
            if self._equivalent(t.description, tool_name):
                self.mark(t.id, status, result)
                return t
        return None

    def is_complete(self) -> bool:
        return bool(self.tasks) and all(t.status in ("complete", "skipped") for t in self.tasks)

    def pending_count(self) -> int:
        return sum(1 for t in self.tasks if t.status == "pending")

    def to_dict(self) -> list:
        return [
            {"id": t.id, "description": t.description, "status": t.status,
             "dependencies": t.dependencies, "result": t.result}
            for t in self.tasks
        ]
