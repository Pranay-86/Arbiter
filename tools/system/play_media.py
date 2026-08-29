import os
import platform
import subprocess
from pathlib import Path
from tools.tool_base import Tool
from core.logger import get_logger

logger = get_logger("play_media")
_OS = platform.system()

_DETACHED = dict(
    stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL,
    stdin=subprocess.DEVNULL,
)


class PlayMediaTool(Tool):

    name = "play_media"
    description = (
        "Play a video or audio file using the system's default media player. "
        "Supports mp4, mp3, wav, avi, mkv, etc. "
        "Can also play YouTube or streaming URLs if VLC is installed."
    )
    parameters = {
        "path": "string — file path or URL of the media to play"
    }

    def execute(self, path: str) -> dict:
        if not path or not path.strip():
            return {"error": "No media path or URL provided."}

        path   = path.strip()
        is_url = path.startswith("http://") or path.startswith("https://")

        if not is_url:
            p = Path(path).expanduser().resolve()
            if not p.exists():
                return {"error": f"File not found: '{path}'"}
            path = str(p)

        try:
            # Try VLC first (handles URLs and all formats)
            vlc_result = self._try_vlc(path)
            if vlc_result:
                return vlc_result

            # Fall back to OS default player — fully detached
            if _OS == "Windows":
                os.startfile(path)
            elif _OS == "Darwin":
                subprocess.Popen(["open", path], **_DETACHED, start_new_session=True)
            else:
                subprocess.Popen(["xdg-open", path], **_DETACHED, start_new_session=True)

            logger.info("play_media: '%s'", path)
            return {"status": "playing", "path": path}

        except Exception as exc:
            logger.error("play_media error: %s", exc)
            return {"error": str(exc)}

    def _try_vlc(self, path: str) -> dict:
        vlc_names = {
            "Windows": [
                "vlc",
                "C:\\Program Files\\VideoLAN\\VLC\\vlc.exe",
                "C:\\Program Files (x86)\\VideoLAN\\VLC\\vlc.exe",
            ],
            "Darwin":  ["/Applications/VLC.app/Contents/MacOS/VLC"],
            "Linux":   ["vlc"],
        }
        for vlc in vlc_names.get(_OS, ["vlc"]):
            try:
                subprocess.Popen(
                    [vlc, path],
                    **_DETACHED,
                    start_new_session=True,
                )
                logger.info("play_media: VLC → '%s'", path)
                return {"status": "playing", "player": "VLC", "path": path}
            except FileNotFoundError:
                continue
        return {}
