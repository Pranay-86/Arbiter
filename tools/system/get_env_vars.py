import os
from tools.tool_base import Tool
from core.logger import get_logger

logger = get_logger("get_env_vars")


class GetEnvVarsTool(Tool):

    name = "get_env_vars"
    description = (
        "Read environment variables from the system. "
        "Provide a specific name to get one variable, or leave empty to list all."
    )
    parameters = {
        "name": "string — optional variable name (e.g. PATH, HOME, USERNAME)"
    }

    def execute(self, name: str = "") -> dict:
        if name:
            value = os.environ.get(name.strip())
            if value is None:
                return {"error": f"Environment variable '{name}' not found."}
            return {"name": name, "value": value}

        # Return all env vars (safe subset — skip very long ones like PATH)
        result = {}
        for k, v in os.environ.items():
            result[k] = v[:200] + "..." if len(v) > 200 else v

        logger.info("get_env_vars: returned %d variables", len(result))
        return {"variables": result, "count": len(result)}
