from tools.tool_base import Tool
from core.logger import get_logger

logger = get_logger("clipboard")


class GetClipboardTool(Tool):

    name = "get_clipboard"
    description = "Read the current text content of the clipboard."
    parameters = {}

    def execute(self) -> dict:
        try:
            import pyperclip
            text = pyperclip.paste()
            logger.info("get_clipboard: %d chars", len(text))
            return {"content": text}
        except ImportError:
            return {"error": "pyperclip not installed. Run: pip install pyperclip"}
        except Exception as exc:
            return {"error": str(exc)}


class SetClipboardTool(Tool):

    name = "set_clipboard"
    description = "Write text to the clipboard so the user can paste it anywhere."
    parameters = {
        "content": "string — text to copy to clipboard"
    }

    def execute(self, content: str) -> dict:
        try:
            import pyperclip
            pyperclip.copy(content)
            logger.info("set_clipboard: %d chars", len(content))
            return {"status": "copied", "length": len(content)}
        except ImportError:
            return {"error": "pyperclip not installed. Run: pip install pyperclip"}
        except Exception as exc:
            return {"error": str(exc)}
