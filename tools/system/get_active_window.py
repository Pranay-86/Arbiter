import platform
from tools.tool_base import Tool
from core.logger import get_logger

logger = get_logger("get_active_window")
_OS = platform.system()


class GetActiveWindowTool(Tool):

    name = "get_active_window"
    description = (
        "Get the title and process name of the currently focused window. "
        "Useful before using type_text or mouse_click to confirm the right window is active."
    )
    parameters = {}

    def execute(self) -> dict:
        try:
            if _OS == "Windows":
                return self._windows()
            elif _OS == "Darwin":
                return self._macos()
            else:
                return self._linux()
        except Exception as exc:
            logger.error("get_active_window error: %s", exc)
            return {"error": str(exc)}

    def _windows(self) -> dict:
        import subprocess
        ps = (
            'Add-Type @"\n'
            'using System;\n'
            'using System.Runtime.InteropServices;\n'
            'using System.Text;\n'
            'public class Win32 {\n'
            '    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();\n'
            '    [DllImport("user32.dll")] public static extern int GetWindowText(IntPtr h, StringBuilder s, int n);\n'
            '    [DllImport("user32.dll")] public static extern int GetWindowThreadProcessId(IntPtr h, out int p);\n'
            '}\n'
            '"@ -ErrorAction SilentlyContinue\n'
            '$h = [Win32]::GetForegroundWindow()\n'
            '$sb = New-Object System.Text.StringBuilder 256\n'
            '[Win32]::GetWindowText($h, $sb, 256) | Out-Null\n'
            '$pid = 0\n'
            '[Win32]::GetWindowThreadProcessId($h, [ref]$pid) | Out-Null\n'
            '$proc = Get-Process -Id $pid -ErrorAction SilentlyContinue\n'
            'Write-Output "$($sb.ToString())|$($proc.Name)"'
        )
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive",
             "-ExecutionPolicy", "Bypass", "-Command", ps],
            capture_output=True, text=True, timeout=10
        )
        if result.returncode == 0:
            parts = result.stdout.strip().split("|")
            return {
                "title":   parts[0].strip() if parts else "",
                "process": parts[1].strip() if len(parts) > 1 else "",
            }
        return {"error": result.stderr.strip()}

    def _macos(self) -> dict:
        import subprocess
        script = (
            'tell application "System Events"\n'
            '    set f to first application process whose frontmost is true\n'
            '    return name of f\n'
            'end tell'
        )
        result = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True, text=True, timeout=5
        )
        return {"process": result.stdout.strip(), "title": ""}

    def _linux(self) -> dict:
        import subprocess
        try:
            wid = subprocess.run(
                ["xdotool", "getactivewindow"],
                capture_output=True, text=True, timeout=5
            ).stdout.strip()
            title = subprocess.run(
                ["xdotool", "getwindowname", wid],
                capture_output=True, text=True, timeout=5
            ).stdout.strip()
            return {"title": title, "window_id": wid}
        except FileNotFoundError:
            return {"error": "xdotool not installed. Run: sudo apt install xdotool"}
