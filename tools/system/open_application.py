import platform
import subprocess
from tools.tool_base import Tool
from core.logger import get_logger

logger = get_logger("open_application")

_OS = platform.system()

_BLACKLIST_WORDS = [
    "uninstall", "setup", "install", "update", "repair",
    "remove", "readme", "crash", "report", "redist",
    "migrate", "vcredist", "directx", "helper",
]

# Shared Popen kwargs that fully detach the child process from our terminal
_DETACHED = dict(
    stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL,
    stdin=subprocess.DEVNULL,
)


class OpenApplicationTool(Tool):

    name = "open_application"
    description = (
        "Open any application by searching for it like the Windows Start Menu. "
        "Works with classic apps, UWP/Store apps (Notepad, Outlook, Teams), games. "
        "Examples: 'outlook', 'wuthering waves', 'notepad', 'chrome', 'spotify'"
    )
    parameters = {
        "app": "string — app name as you would type in the Start Menu search bar"
    }

    def execute(self, app: str) -> dict:
        if not app or not app.strip():
            return {"status": "error", "message": "No application name provided."}
        app = app.strip()
        logger.info("open_application: '%s' on %s", app, _OS)
        if _OS == "Windows":
            return self._open_windows(app)
        elif _OS == "Darwin":
            return self._open_macos(app)
        else:
            return self._open_linux(app)

    # ------------------------------------------------------------------ #
    #  Windows                                                             #
    # ------------------------------------------------------------------ #

    def _open_windows(self, app: str) -> dict:
        # Strategy 1: Start Menu .lnk shortcuts
        lnk_path = self._search_start_menu(app)
        if lnk_path:
            logger.info("Launching via .lnk: %s", lnk_path)
            ps = (
                f'try {{ Start-Process -FilePath "{lnk_path}" -ErrorAction Stop; '
                'Write-Output "ok" } '
                'catch { Write-Output "fail:$($_.Exception.Message)" }'
            )
            r = self._run_powershell(ps)
            stdout = r.get("stdout", "")
            if stdout == "ok":
                name = lnk_path.split("\\")[-1].replace(".lnk", "")
                return {"status": "success", "result": f"'{name}' launched."}
            logger.warning("Strategy 1 (.lnk) failed for '%s': %s", app, stdout)

        # Strategy 2: Shell.Application AppsFolder (UWP / Store apps)
        # Start-Process failures inside AppsFolder launches are commonly
        # non-terminating, so wrap it explicitly and only report
        # "launched" once Start-Process itself didn't throw — previously
        # Write-Output ran unconditionally after Start-Process, so a
        # failed launch (bad app id, missing package, etc.) was reported
        # as success with nothing actually opening.
        ps_uwp = (
            '$shell = New-Object -ComObject Shell.Application\n'
            '$items = $shell.NameSpace("shell:AppsFolder").Items()\n'
            f'$q = "{app}".ToLower()\n'
            '$best = $null; $bestScore = 0\n'
            'foreach ($item in $items) {\n'
            '    $n = $item.Name.ToLower()\n'
            '    $score = 0\n'
            '    if ($n -eq $q)           { $score = 100 }\n'
            '    elseif ($n -like "$q*")  { $score = 80  }\n'
            '    elseif ($n -like "*$q*") { $score = 50  }\n'
            '    $bad = @("uninstall","setup","install","update","repair","remove")\n'
            '    foreach ($b in $bad) { if ($n -like "*$b*") { $score -= 300 } }\n'
            '    if ($score -gt $bestScore) { $bestScore = $score; $best = $item }\n'
            '}\n'
            'if ($best -and $bestScore -gt 0) {\n'
            '    $appId = $best.Path\n'
            '    try {\n'
            '        Start-Process -FilePath "explorer.exe" -ArgumentList "shell:AppsFolder\\$appId" -ErrorAction Stop\n'
            '        Write-Output "launched:$($best.Name)"\n'
            '    } catch { Write-Output "fail:$($_.Exception.Message)" }\n'
            '} else { Write-Output "notfound" }'
        )
        r2 = self._run_powershell(ps_uwp)
        stdout = r2.get("stdout", "")
        if stdout.startswith("launched:"):
            name = stdout.split("launched:")[-1].strip()
            return {"status": "success", "result": f"'{name}' launched."}
        if stdout.startswith("fail:"):
            logger.warning("Strategy 2 (UWP) failed for '%s': %s", app, stdout)

        # Strategy 3: Direct Start-Process (last resort — anything on PATH
        # or with a registered file-type/protocol association)
        ps3 = (
            f'try {{ Start-Process -FilePath "{app}" -ErrorAction Stop; '
            'Write-Output "ok" } '
            'catch { Write-Output "fail:$($_.Exception.Message)" }'
        )
        r3 = self._run_powershell(ps3)
        stdout3 = r3.get("stdout", "")
        if stdout3 == "ok":
            return {"status": "success", "result": f"'{app}' launched."}
        logger.warning("Strategy 3 (Start-Process) failed for '%s': %s", app, stdout3)

        return {
            "status": "error",
            "message": f"Could not find '{app}'. Make sure it is installed."
        }

    def _search_start_menu(self, query: str) -> str:
        escaped = query.replace('"', '').replace("'", "")
        ps = (
            f'$q = "{escaped}".ToLower()\n'
            '$dirs = @(\n'
            '    "$env:APPDATA\\Microsoft\\Windows\\Start Menu\\Programs",\n'
            '    "C:\\ProgramData\\Microsoft\\Windows\\Start Menu\\Programs"\n'
            ')\n'
            '$best = $null; $bestScore = 0\n'
            'foreach ($dir in $dirs) {\n'
            '    Get-ChildItem -Path $dir -Recurse -Filter "*.lnk" -EA SilentlyContinue | ForEach-Object {\n'
            '        $n = $_.BaseName.ToLower()\n'
            '        $score = 0\n'
            '        if ($n -eq $q)           { $score = 100 }\n'
            '        elseif ($n -like "$q*")  { $score = 80  }\n'
            '        elseif ($n -like "*$q*") { $score = 50  }\n'
            '        $bad = @("uninstall","setup","install","update","repair","remove","readme","crash","redist","migrate")\n'
            '        foreach ($b in $bad) { if ($n -like "*$b*") { $score -= 300 } }\n'
            '        if ($score -gt $bestScore) { $bestScore = $score; $best = $_.FullName }\n'
            '    }\n'
            '}\n'
            'if ($best -and $bestScore -gt 0) { Write-Output "match:$bestScore`:$best" }\n'
            'else { Write-Output "none" }'
        )
        r = self._run_powershell(ps)
        stdout = r.get("stdout", "")
        if stdout.startswith("match:"):
            parts = stdout.split(":", 2)
            try:
                score = int(parts[1])
                path  = parts[2].strip()
                if score > 0 and path:
                    return path
            except (IndexError, ValueError):
                pass
        return ""

    @staticmethod
    def _run_powershell(script: str) -> dict:
        """
        Run a PowerShell command and return its stdout.
        stderr is discarded — we only care about structured output via Write-Output.
        """
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive",
                 "-ExecutionPolicy", "Bypass", "-Command", script],
                stdout=subprocess.PIPE,   # capture structured output
                stderr=subprocess.DEVNULL, # discard noise
                stdin=subprocess.DEVNULL,
                text=True,
                timeout=15,
            )
            stdout = proc.stdout.strip()
            bad    = proc.returncode != 0 or stdout in ("notfound", "none", "")
            return {"status": "error" if bad else "success", "stdout": stdout}
        except subprocess.TimeoutExpired:
            return {"status": "error", "stdout": ""}
        except FileNotFoundError:
            return {"status": "error", "stdout": "PowerShell not found."}
        except Exception as exc:
            return {"status": "error", "stdout": str(exc)}

    # ------------------------------------------------------------------ #
    #  macOS                                                               #
    # ------------------------------------------------------------------ #

    def _open_macos(self, app: str) -> dict:
        try:
            r = subprocess.run(
                ["mdfind", f"kMDItemKind == 'Application' && kMDItemDisplayName == '*{app}*'"],
                capture_output=True, text=True, timeout=5,
            )
            matches = [
                l.strip() for l in r.stdout.splitlines()
                if l.strip() and not any(b in l.lower() for b in _BLACKLIST_WORDS)
            ]
            if matches:
                subprocess.Popen(["open", matches[0]], **_DETACHED,
                                 start_new_session=True)
                name = matches[0].split("/")[-1].replace(".app", "")
                return {"status": "success", "result": f"'{name}' launched."}
            r2 = subprocess.run(["open", "-a", app], capture_output=True,
                                text=True, timeout=5)
            if r2.returncode == 0:
                return {"status": "success", "result": f"'{app}' launched."}
            return {"status": "error", "message": r2.stderr.strip()}
        except Exception as exc:
            return {"status": "error", "message": str(exc)}

    # ------------------------------------------------------------------ #
    #  Linux                                                               #
    # ------------------------------------------------------------------ #

    def _open_linux(self, app: str) -> dict:
        import os as _os
        search_dirs = [
            "/usr/share/applications/",
            _os.path.expanduser("~/.local/share/applications/"),
        ]
        best_path  = ""
        best_score = 0
        for d in search_dirs:
            try:
                for fname in _os.listdir(d):
                    if not fname.endswith(".desktop"):
                        continue
                    n     = fname.replace(".desktop", "").lower()
                    score = 0
                    if n == app.lower():             score = 100
                    elif n.startswith(app.lower()):  score = 80
                    elif app.lower() in n:           score = 50
                    for b in _BLACKLIST_WORDS:
                        if b in n:
                            score -= 300
                    if score > best_score:
                        best_score = score
                        best_path  = _os.path.join(d, fname)
            except OSError:
                continue
        try:
            if best_path:
                subprocess.Popen(["xdg-open", best_path], **_DETACHED,
                                 start_new_session=True)
                return {"status": "success", "result": f"'{app}' launched."}
            subprocess.Popen([app], **_DETACHED, start_new_session=True)
            return {"status": "success", "result": f"'{app}' launched."}
        except FileNotFoundError:
            return {"status": "error", "message": f"'{app}' not found."}
        except Exception as exc:
            return {"status": "error", "message": str(exc)}
