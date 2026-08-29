import platform
import subprocess
from tools.tool_base import Tool
from core.logger import get_logger

logger = get_logger("close_application")
_OS = platform.system()


class CloseApplicationTool(Tool):

    name = "close_application"
    description = (
        "Close a running application by name. "
        "Examples: 'notepad', 'chrome', 'outlook', 'vlc'"
    )
    parameters = {
        "app": "string — name of the application to close"
    }

    def execute(self, app: str) -> dict:
        if not app or not app.strip():
            return {"error": "No application name provided."}

        app = app.strip()

        try:
            if _OS == "Windows":
                for name in [app, app + ".exe"]:
                    result = subprocess.run(
                        ["taskkill", "/F", "/IM", name],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        stdin=subprocess.DEVNULL,
                    )
                    if result.returncode == 0:
                        logger.info("close_application: killed '%s'", name)
                        return {"status": "success", "result": f"'{name}' closed."}
                return {"status": "error", "message": f"No running process found matching '{app}'."}

            else:
                result = subprocess.run(
                    ["pkill", "-i", app],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    stdin=subprocess.DEVNULL,
                )
                if result.returncode == 0:
                    return {"status": "success", "result": f"'{app}' closed."}
                return {"status": "error", "message": f"No process matching '{app}' found."}

        except Exception as exc:
            logger.error("close_application error: %s", exc)
            return {"status": "error", "message": str(exc)}
