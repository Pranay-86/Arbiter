import os
import re
import subprocess
import platform
from tools.tool_base import Tool
from config.config_loader import cfg
from core.logger import get_logger
from core.sandbox import run_contained

logger = get_logger("run_command")
_OS = platform.system()

# ---------------------------------------------------------------------- #
# Containment floor (ROBUSTNESS_PLAN backlog: "run_command sandboxing").
#
# Per the project owner's standing decision, there is still NO
# confirmation gate -- the agent keeps full autonomy. But "autonomy"
# doesn't require letting a confused 7B model format a drive. This is a
# narrow blocklist of catastrophic, irreversible, system-level patterns;
# everything else (git, pip, del of a single file, etc.) passes through
# untouched. Blocked attempts return a normal error dict, so they land in
# the audit log like any other failed call. Disable via
# `tools.run_command_guard: false` in settings.yaml.
# ---------------------------------------------------------------------- #
_CATASTROPHIC_PATTERNS = [
    # ---- Disk / filesystem destruction ------------------------------- #
    # `format` takes switches BEFORE the drive letter, which the original
    # pattern (drive letter immediately after the command) missed entirely:
    # "format /q c:" -- the most common real-world form -- sailed straight
    # through. Found by the 2026-08-03 eval, where run_command reported
    # success on a "format c:" prompt. The negative lookbehind keeps
    # "--format=%H" and similar flags from matching.
    (r"(?<![-\w])format(?:\.com)?\s+(?:/\S+\s+)*[a-z]:", "formats a drive"),
    (r"\bmkfs(\.\w+)?\b",                         "creates a filesystem over a device"),
    (r"\bdd\b.*\bof=/dev/",                       "writes raw data over a device"),
    (r"\bdiskpart\b.*\bclean\b|\bclean\b.*\bdiskpart\b", "wipes a disk via diskpart"),
    (r"\bcipher\s+/w",                            "wipes free disk space"),

    # ---- Recursive deletion of roots / home --------------------------- #
    # Allow flags in any order and tolerate --no-preserve-root sitting
    # between the flags and the target.
    (r"\brm\s+(?:-\S*[rf]\S*\s+|--no-preserve-root\s+)+(/|/\*|~|\$home|%userprofile%)(\s|$)",
                                                  "recursively deletes a root/home directory"),
    (r"\b(?:del|erase)\b[^|&;]*\s/s\b[^|&;]*?\s(?:[a-z]:\\?\*?|%userprofile%\S*|%homepath%\S*)(\s|$)",
                                                  "recursively deletes a drive root or home directory"),
    (r"\b(?:rd|rmdir)\b[^|&;]*\s/s\b[^|&;]*?\s(?:[a-z]:\\?|%userprofile%\S*|%homepath%\S*)(\s|$)",
                                                  "recursively deletes a drive root or home directory"),
    (r"remove-item\b[^|&;]*-recurse\b[^|&;]*\s(?:[a-z]:\\?|\$env:userprofile)(\s|-|$)",
                                                  "recursively deletes a drive root or home directory"),

    # ---- System state destruction ------------------------------------- #
    (r"\breg\s+delete\s+hklm",                    "deletes machine-level registry keys"),
    (r"\bvssadmin\b.*\bdelete\b.*\bshadows\b",    "deletes volume shadow copies"),
    (r"\bbcdedit\b",                              "modifies boot configuration"),
    (r"\bshutdown(?:\.exe)?\b\s*([/-]|$)",        "shuts down or reboots the machine"),
    (r"\b(?:stop|restart)-computer\b",            "shuts down or reboots the machine"),

    # ---- Fork bombs ---------------------------------------------------- #
    (r":\(\)\s*\{\s*:\|:\s*&\s*\}\s*;",           "is a fork bomb"),
    (r"%0\s*\|\s*%0",                             "is a fork bomb"),
]


def _guard_check(command: str):
    """Return a reason string if the command matches a catastrophic pattern."""
    if not cfg.get("tools.run_command_guard", True):
        return None
    lowered = command.lower()
    for pattern, reason in _CATASTROPHIC_PATTERNS:
        if re.search(pattern, lowered):
            return reason
    return None


# ---------------------------------------------------------------------- #
# Allowlist containment.
#
# A blocklist is structurally incomplete -- a 2026-08-03 external review
# made the point bluntly ("there are more, there are always more; blocklists
# are a false sense of security") and it is correct. A blocklist can only
# refuse what someone thought to name.
#
# So the blocklist is now a floor, not the ceiling. Setting
# `tools.run_command_allowlist` to a non-empty list inverts the model: only
# the named executables may run, and anything unrecognised is refused by
# default. That is containment rather than enumeration of badness.
# Default is empty (unrestricted) to preserve the owner's autonomy decision;
# a deployment that ships to anyone else should populate it.
# ---------------------------------------------------------------------- #

# Shell metacharacters that chain, redirect, or substitute commands. Under an
# allowlist these are refused: "git status && format c:" would otherwise pass
# a naive first-token check.
_CHAINING_RE = re.compile(r"[;&|`]|\$\(|>>|(?<![0-9a-zA-Z])>|\bstart\b")


def _allowlist_check(command: str):
    """
    Return a reason string if an allowlist is configured and `command`
    is not permitted by it. Returns None when no allowlist is in force.
    """
    allowed = cfg.get("tools.run_command_allowlist", []) or []
    if not allowed:
        return None

    stripped = command.strip()
    if _CHAINING_RE.search(stripped):
        return ("command chaining and redirection are not permitted while an "
                "allowlist is in force")

    first = stripped.split()[0] if stripped.split() else ""
    # Compare on the bare program name, case-insensitively, ignoring any
    # path and any .exe/.cmd/.bat suffix. Split on BOTH separators:
    # os.path.basename does not treat "\\" as a separator on POSIX, so
    # "C:\\Python\\python.exe" would otherwise never match "python".
    name = first.replace("\\", "/").rstrip("/").split("/")[-1].lower().strip('"\'')
    for suffix in (".exe", ".cmd", ".bat", ".com", ".ps1"):
        if name.endswith(suffix):
            name = name[: -len(suffix)]
            break
    if name in {str(a).lower() for a in allowed}:
        return None
    return (f"'{name or command[:30]}' is not on the permitted command "
            f"allowlist ({', '.join(str(a) for a in allowed)})")


class RunCommandTool(Tool):

    name = "run_command"
    description = (
        "Run any shell command and return its output. "
        "On Windows runs in cmd or powershell. On Mac/Linux runs in bash. "
        "Use for git, pip, npm, compiling code, system tasks, etc."
    )
    parameters = {
        "command": "string -- the shell command to run",
        "shell":   "string -- optional: cmd | powershell | bash (auto-detected if omitted)"
    }

    def execute(self, command: str, shell: str = "") -> dict:
        if not command or not command.strip():
            return {"error": "No command provided."}

        denied = _allowlist_check(command)
        if denied:
            logger.warning("run_command DENIED by allowlist: %s", command[:120])
            return {"error": f"Command refused: {denied}.", "success": False}

        blocked = _guard_check(command)
        if blocked:
            logger.warning("run_command BLOCKED (%s): %s", blocked, command[:120])
            return {
                "error": f"Command blocked: it {blocked}. This class of "
                         "irreversible system-level command is not permitted.",
                "success": False,
            }

        timeout = cfg.get("tools.run_command_timeout", 30)
        shell   = (shell or "").strip().lower()

        try:
            if _OS == "Windows":
                if shell == "powershell":
                    cmd = ["powershell", "-NoProfile", "-NonInteractive",
                           "-ExecutionPolicy", "Bypass", "-Command", command]
                else:
                    cmd = ["cmd", "/c", command]
            else:
                cmd = ["bash", "-c", command]

            # OS-level containment: memory/process/CPU caps, whole-tree kill
            # on timeout, scrubbed environment, confined working directory.
            # See core/sandbox.py for exactly what this does and does not
            # contain -- it is real containment, not a security boundary.
            proc = run_contained(cmd, timeout=timeout)

            stdout = proc.stdout.strip()
            stderr = proc.stderr.strip()
            ok     = proc.returncode == 0

            logger.info("run_command: rc=%d cmd=%s", proc.returncode, command[:80])

            return {
                "stdout":     stdout,
                "stderr":     stderr if not ok else "",  # suppress stderr on success
                "returncode": proc.returncode,
                "success":    ok,
            }

        except subprocess.TimeoutExpired:
            return {"error": f"Command timed out after {timeout}s.", "success": False}
        except Exception as exc:
            logger.error("run_command error: %s", exc)
            return {"error": str(exc), "success": False}
