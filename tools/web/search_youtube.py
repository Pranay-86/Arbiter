import requests
from tools.tool_base import Tool
from config.config_loader import cfg
from core.logger import get_logger

logger = get_logger("search_youtube")


class SearchYouTubeTool(Tool):

    name = "search_youtube"
    description = (
        "Search YouTube for videos and return their titles and URLs. "
        "Use open_url after this to play a video in the browser."
    )
    parameters = {
        "query": "string — what to search for on YouTube"
    }

    def execute(self, query: str) -> list:
        if not query or not query.strip():
            return {"error": "No search query provided."}

        max_results = cfg.get("search.max_results", 5)

        try:
            # Use the YouTube search page directly (no API key needed)
            from ddgs import DDGS
            results = []
            with DDGS() as ddgs:
                for r in ddgs.text(
                    f"site:youtube.com {query}",
                    max_results=max_results
                ):
                    link = r.get("href", "")
                    if "youtube.com/watch" in link or "youtu.be" in link:
                        results.append({
                            "title": r.get("title", ""),
                            "url":   link,
                        })

            if not results:
                # Fallback: construct a YouTube search URL
                encoded = query.replace(" ", "+")
                return [{
                    "title": f"YouTube search: {query}",
                    "url":   f"https://www.youtube.com/results?search_query={encoded}"
                }]

            logger.info("search_youtube: %d results for '%s'", len(results), query)
            return results

        except Exception as exc:
            logger.error("search_youtube error: %s", exc)
            encoded = query.replace(" ", "+")
            return [{
                "title": f"YouTube search: {query}",
                "url":   f"https://www.youtube.com/results?search_query={encoded}"
            }]
