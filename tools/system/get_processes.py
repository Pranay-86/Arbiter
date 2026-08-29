import psutil
from tools.tool_base import Tool
from core.logger import get_logger

logger = get_logger("get_processes")


class GetProcessesTool(Tool):

    name = "get_processes"
    description = (
        "List all currently running processes on the computer, "
        "optionally filtered by name. Returns name, PID, CPU%, memory%."
    )
    parameters = {
        "filter": "string — optional name filter (e.g. chrome, python)"
    }

    def execute(self, filter: str = "") -> list:
        f = filter.strip().lower()
        results = []

        for proc in psutil.process_iter(["pid", "name", "cpu_percent", "memory_percent"]):
            try:
                info = proc.info
                name = info.get("name", "") or ""
                if f and f not in name.lower():
                    continue
                results.append({
                    "name":    name,
                    "pid":     info.get("pid"),
                    "cpu":     round(info.get("cpu_percent") or 0, 1),
                    "memory":  round(info.get("memory_percent") or 0, 2),
                })
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue

        results.sort(key=lambda x: x["cpu"], reverse=True)
        logger.info("get_processes: %d processes (filter='%s')", len(results), f)
        return results[:50]
