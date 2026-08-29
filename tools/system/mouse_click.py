import time
from tools.tool_base import Tool
from core.logger import get_logger

logger = get_logger("mouse_click")


class MouseClickTool(Tool):

    name = "mouse_click"
    description = (
        "Move the mouse to a position and click. "
        "Use take_screenshot first to identify coordinates. "
        "Button: left (default), right, double."
    )
    parameters = {
        "x":      "string — horizontal screen coordinate",
        "y":      "string — vertical screen coordinate",
        "button": "string — left | right | double (default: left)"
    }

    def execute(self, x: str = "", y: str = "", button: str = "left") -> dict:
        try:
            import pyautogui
        except ImportError:
            return {"error": "pyautogui not installed. Run: pip install pyautogui"}

        if not x or not y:
            return {"error": "Both x and y coordinates are required."}

        try:
            xi = int(float(x))
            yi = int(float(y))
        except ValueError:
            return {"error": f"Invalid coordinates: x='{x}' y='{y}'"}

        button = (button or "left").strip().lower()

        try:
            pyautogui.moveTo(xi, yi, duration=0.2)
            if button == "double":
                pyautogui.doubleClick(xi, yi)
            elif button == "right":
                pyautogui.rightClick(xi, yi)
            else:
                pyautogui.click(xi, yi)

            logger.info("mouse_click: %s click at (%d, %d)", button, xi, yi)
            return {"status": "clicked", "x": xi, "y": yi, "button": button}

        except Exception as exc:
            logger.error("mouse_click error: %s", exc)
            return {"error": str(exc)}
