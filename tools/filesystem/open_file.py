import os
import platform
import subprocess
from pathlib import Path
from tools.tool_base import Tool
from core.logger import get_logger

logger = get_logger("open_file")
_OS = platform.system()


class OpenFileTool(Tool):

    name = "open_file"
    description = (
        "Open any file with its default application — same as double-clicking it. "
        "Works for videos, PDFs, images, documents, code files, text files, etc."
    )
    parameters = {
        "path": "string — full or relative path to the file to open"
    }

    def execute(self, path: str) -> dict:
        if not path or not path.strip():
            return {"error": "No file path provided."}

        p = Path(path).expanduser().resolve()
        if not p.exists():
            return {"error": f"File not found: '{path}'"}

        try:
            if _OS == "Windows":
                self._open_windows(str(p))
            elif _OS == "Darwin":
                self._run_and_verify(["open", str(p)])
            else:
                self._run_and_verify(["xdg-open", str(p)])

            logger.info("open_file: '%s'", p)
            return {"status": "opened", "path": str(p)}

        except Exception as exc:
            logger.error("open_file error: %s", exc)
            return {"error": str(exc)}

    @staticmethod
    def _run_and_verify(cmd: list):
        """
        macOS/Linux launchers (`open`, `xdg-open`) return immediately after
        spawning the target app — they don't block until it exits — so this
        stays effectively fire-and-forget from the user's perspective, but
        we now actually wait the short time it takes the launcher itself to
        report success/failure instead of assuming it worked.
        """
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=10,
        )
        if proc.returncode != 0:
            raise RuntimeError((proc.stderr or "").strip() or f"'{cmd[0]}' exited {proc.returncode}")

    @staticmethod
    def _open_windows(path: str):
        """
        Launches via PowerShell Start-Process (async — doesn't wait for the
        opened app to exit, only for it to launch) wrapped in try/catch so
        a launch failure actually surfaces as one, instead of the previous
        fire-and-forget Popen() which reported "opened" unconditionally
        the instant powershell.exe itself spawned — regardless of whether
        Start-Process inside it ever actually succeeded. That mismatch is
        exactly what caused every open_file call to claim success even
        when nothing visibly opened (same root cause fixed in
        open_application.py's launch strategies).

        The outer `-WindowStyle Hidden` hides *this* powershell.exe's own
        console window — it is not passed to the inner Start-Process, so
        the target app's window still opens normally and visibly.
        """
        escaped = path.replace("'", "''")   # escape single quotes for PS
        ps_cmd = (
            f"try {{ Start-Process -FilePath '{escaped}' -ErrorAction Stop; "
            'Write-Output "ok" } '
            'catch { Write-Output "fail:$($_.Exception.Message)" }'
        )

        proc = subprocess.run(
            [
                "powershell", "-NoProfile", "-NonInteractive",
                "-WindowStyle", "Hidden",
                "-ExecutionPolicy", "Bypass",
                "-Command", ps_cmd,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            text=True,
            timeout=10,
        )
        stdout = (proc.stdout or "").strip()
        if stdout != "ok":
            raise RuntimeError(stdout or f"PowerShell exited {proc.returncode} with no output.")
