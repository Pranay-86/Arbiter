import psutil
from tools.tool_base import Tool
from core.logger import get_logger

logger = get_logger("kill_process")


class KillProcessTool(Tool):

    name = "kill_process"
    description = "Kill a running process by its PID or name."
    parameters = {
        "pid":  "string — process ID to kill (use get_processes to find PIDs)",
        "name": "string — process name to kill (kills all matching processes)"
    }

    def execute(self, pid: str = "", name: str = "") -> dict:
        killed = []

        if pid:
            try:
                p = psutil.Process(int(pid))
                p.kill()
                killed.append(f"PID {pid}")
                logger.info("kill_process: killed PID %s", pid)
            except psutil.NoSuchProcess:
                return {"error": f"No process with PID {pid}."}
            except Exception as exc:
                return {"error": str(exc)}

        elif name:
            name_lower = name.strip().lower()
            for proc in psutil.process_iter(["pid", "name"]):
                try:
                    if name_lower in (proc.info["name"] or "").lower():
                        proc.kill()
                        killed.append(f"{proc.info['name']} (PID {proc.info['pid']})")
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue

            if not killed:
                return {"error": f"No process matching '{name}' found."}

        else:
            return {"error": "Provide either pid or name."}

        return {"status": "killed", "processes": killed}
