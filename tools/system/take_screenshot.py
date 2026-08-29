import os
from pathlib import Path
from datetime import datetime
from tools.tool_base import Tool
from config.config_loader import cfg
from core.logger import get_logger

logger = get_logger("take_screenshot")


class TakeScreenshotTool(Tool):

    name = "take_screenshot"
    description = (
        "Take a screenshot of the entire screen and save it as a PNG file."
    )
    parameters = {
        "path": "string — optional save path (auto-named if omitted)"
    }

    def execute(self, path: str = "") -> dict:
        try:
            import pyautogui
        except ImportError:
            return {"error": "pyautogui not installed. Run: pip install pyautogui"}

        if not path:
            ts      = datetime.now().strftime("%Y%m%d_%H%M%S")
            out_dir = cfg.get("tools.screenshots_dir", "screenshots")
            Path(out_dir).mkdir(parents=True, exist_ok=True)
            path = os.path.join(out_dir, f"screenshot_{ts}.png")

        try:
            img = pyautogui.screenshot()
            img.save(path)
            logger.info("take_screenshot: saved to %s", path)
            return {"status": "captured", "path": path}
        except Exception as exc:
            logger.error("take_screenshot error: %s", exc)
            return {"error": str(exc)}
