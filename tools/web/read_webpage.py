import requests
from bs4 import BeautifulSoup
from tools.tool_base import Tool
from config.config_loader import cfg
from core.logger import get_logger
from core.content_safety import sanitize_external_text

logger = get_logger("read_webpage")


class ReadWebpageTool(Tool):

    name = "read_webpage"
    description = (
        "Fetch and extract readable text from a webpage URL. "
        "Use when the user asks to read or summarise a specific page."
    )
    parameters = {
        "url": "string — full URL of the webpage (must include https://)"
    }

    def execute(self, url: str) -> str:
        max_chars = cfg.get("tools.webpage_max_chars", 4000)
        timeout   = cfg.get("agent.timeout", 30)

        headers = {"User-Agent": "Mozilla/5.0 (compatible; Arbiter/1.0)"}

        try:
            response = requests.get(
                url, headers=headers, timeout=timeout, verify=True
            )
            response.raise_for_status()
        except requests.RequestException as exc:
            logger.error("read_webpage failed for %s: %s", url, exc)
            return {"error": str(exc)}

        soup = BeautifulSoup(response.text, "html.parser")

        # Remove nav, scripts, styles for cleaner output
        for tag in soup(["script", "style", "nav", "footer", "header"]):
            tag.decompose()

        text = " ".join(p.get_text(separator=" ") for p in soup.find_all("p"))
        text = " ".join(text.split())  # normalise whitespace
        text = text[:max_chars]

        # This text came from an arbitrary third-party page and flows straight
        # into the planner/reasoner's prompt context — treat it as untrusted.
        return sanitize_external_text(text, source_label=f"webpage: {url}")
