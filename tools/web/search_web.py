from tools.tool_base import Tool
from config.config_loader import cfg
from core.logger import get_logger

logger = get_logger("search_web")


class SearchWebTool(Tool):

    name = "search_web"
    description = "Search the internet for information on any topic."
    parameters = {
        "query": "string — the search query"
    }

    def execute(self, query: str):
        from ddgs import DDGS

        max_results = cfg.get("search.max_results", 5)
        results = []

        try:
            with DDGS() as ddgs:
                for r in ddgs.text(query, max_results=max_results):
                    results.append({
                        "title":   r.get("title"),
                        "link":    r.get("href"),
                        "snippet": r.get("body"),
                    })
        except Exception as exc:
            logger.error("search_web failed: %s", exc)
            return {"error": str(exc)}

        return results
