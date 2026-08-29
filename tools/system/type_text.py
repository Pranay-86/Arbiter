import time
from tools.tool_base import Tool
from config.config_loader import cfg
from core.logger import get_logger

logger = get_logger("type_text")


class TypeTextTool(Tool):

    name = "type_text"
    description = (
        "Type text or press keyboard shortcuts into the active window. "
        "Use hotkeys like 'ctrl+s', 'ctrl+c', 'alt+f4', 'enter', 'tab', etc."
    )
    parameters = {
        "text":    "string — text to type (leave empty if using hotkey)",
        "hotkey":  "string — keyboard shortcut to press (e.g. ctrl+s, alt+f4, win+d)",
        "delay":   "string — seconds to wait before typing (default 0)"
    }

    def execute(self, text: str = "", hotkey: str = "", delay: str = "0") -> dict:
        try:
            import pyautogui
        except ImportError:
            return {"error": "pyautogui not installed. Run: pip install pyautogui"}

        try:
            wait = float(delay) if delay else 0
            if wait > 0:
                time.sleep(wait)

            if hotkey:
                keys = [k.strip() for k in hotkey.lower().split("+")]
                pyautogui.hotkey(*keys)
                logger.info("type_text: hotkey %s", hotkey)
                return {"status": "pressed", "hotkey": hotkey}

            if text:
                pyautogui.typewrite(text, interval=0.03)
                logger.info("type_text: typed %d chars", len(text))
                return {"status": "typed", "length": len(text)}

            return {"error": "Provide either text or hotkey."}

        except Exception as exc:
            logger.error("type_text error: %s", exc)
            return {"error": str(exc)}
