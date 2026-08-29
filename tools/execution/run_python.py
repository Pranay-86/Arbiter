import json
import os
import subprocess
import sys
import tempfile

from tools.tool_base import Tool
from config.config_loader import cfg
from core.logger import get_logger
from core.sandbox import run_contained

logger = get_logger("run_python")

_LOCALS_MARKER = "<<<ARBITER_LOCALS>>>"
_MAX_OUTPUT_CHARS = 20000

_WRAPPER = """
import json as _arbiter_json

{user_code}

_arbiter_safe = {{}}
for _arbiter_k, _arbiter_v in dict(globals()).items():
    if _arbiter_k.startswith("_"):
        continue
    if isinstance(_arbiter_v, (str, int, float, bool, list, dict, type(None))):
        try:
            _arbiter_json.dumps(_arbiter_v)
            _arbiter_safe[_arbiter_k] = _arbiter_v
        except TypeError:
            pass

print("{marker}" + _arbiter_json.dumps(_arbiter_safe))
"""


class RunPythonTool(Tool):

    name = "run_python"
    description = (
        "Execute a Python code snippet in an isolated subprocess and return its "
        "stdout output and any top-level variables it defines. Use for "
        "calculations and data processing."
    )
    parameters = {
        "code": "string — valid Python code to execute"
    }

    def execute(self, code: str = "") -> dict:
        # Seen in live logs (2026-07-11): the planner called run_python with
        # code="" right after write_file; the empty script exited 0, so the
        # loop reported success while nothing actually ran. Empty code is
        # now a hard error so the planner is forced to retry with the real
        # source (or run_command on the file it just wrote).
        if not code or not code.strip():
            return {"error": "No code provided. Pass the actual Python source "
                             "in 'code' (e.g. the same content just written "
                             "with write_file), or use run_command with "
                             "'python <path>' to execute a saved file."}
        timeout = cfg.get("tools.run_python_timeout", 10)

        # Indent user code isn't needed — it runs at module level in the wrapper,
        # so no indentation transform is required (avoids breaking multi-line code).
        script = _WRAPPER.format(user_code=code, marker=_LOCALS_MARKER)

        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", suffix=".py", delete=False, encoding="utf-8"
            ) as tmp:
                tmp.write(script)
                tmp_path = tmp.name

            # Same OS-level containment as run_command: the subprocess
            # isolation that replaced the no-op SIGALRM timeout now also
            # carries memory/process caps and kills the whole tree on
            # timeout, so a snippet that spawns children cannot outlive it.
            proc = run_contained([sys.executable, tmp_path], timeout=timeout)

            stdout = proc.stdout or ""
            stderr = (proc.stderr or "").strip()

            local_vars = {}
            if _LOCALS_MARKER in stdout:
                stdout, _, tail = stdout.partition(_LOCALS_MARKER)
                try:
                    local_vars = json.loads(tail.strip())
                except (json.JSONDecodeError, ValueError):
                    local_vars = {}

            stdout = stdout.strip()[:_MAX_OUTPUT_CHARS]

            if proc.returncode != 0:
                return {"error": stderr or "Script exited with a non-zero status.",
                        "stdout": stdout, "returncode": proc.returncode}

            return {"stdout": stdout, "locals": local_vars}

        except subprocess.TimeoutExpired:
            logger.warning("run_python: timed out after %ss", timeout)
            return {"error": f"Execution exceeded {timeout}s timeout."}
        except Exception as exc:
            logger.error("run_python error: %s", exc)
            return {"error": f"{type(exc).__name__}: {exc}"}
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
