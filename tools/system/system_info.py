import platform
from tools.tool_base import Tool


class SystemInfoTool(Tool):

    name = "system_info"
    description = "Return operating system and hardware information."
    parameters = {}

    def execute(self) -> dict:
        return {
            "os":       platform.system(),
            "version":  platform.version(),
            "release":  platform.release(),
            "machine":  platform.machine(),
            "processor": platform.processor(),
            "python":   platform.python_version(),
        }
