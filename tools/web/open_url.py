import webbrowser
from tools.tool_base import Tool
from core.logger import get_logger

logger = get_logger("open_url")


class OpenUrlTool(Tool):

    name = "open_url"
    description = (
        "Open a URL in the default web browser. "
        "Use for YouTube videos, websites, Google searches, etc."
    )
    parameters = {
        "url": "string — full URL to open (must include https://)"
    }

    def execute(self, url: str) -> dict:
        if not url or not url.strip():
            return {"error": "No URL provided."}

        url = url.strip()
        if not url.startswith(("http://", "https://")):
            url = "https://" + url

        try:
            webbrowser.open(url)
            logger.info("open_url: %s", url)
            return {"status": "opened", "url": url}
        except Exception as exc:
            logger.error("open_url error: %s", exc)
            return {"error": str(exc)}
