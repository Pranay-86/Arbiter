from tools.tool_base import Tool
from core.logger import get_logger
from memory.knowledge_engine import get_shared_knowledge_engine
from memory import structured_store

logger = get_logger("search_knowledge")


class SearchKnowledgeTool(Tool):
    """
    The other half of ingest_document: KnowledgeEngine.retrieve() existed
    but nothing ever called it, so anything ingested was write-only. This
    tool searches previously ingested documents/papers (semantic search via
    Chroma + related concepts via the knowledge graph) and also surfaces
    matching structured knowledge entries (topic/source/summary) so the
    agent can answer from what it already knows before reaching for the web.
    """

    name = "search_knowledge"
    description = (
        "Search Arbiter's own persistent knowledge base (previously ingested "
        "papers/documents) for information relevant to a query. Prefer this "
        "over search_web when the answer might already be in ingested "
        "documents."
    )
    parameters = {
        "query": "string — what to search for in the knowledge base"
    }

    def execute(self, query: str) -> dict:
        try:
            result = get_shared_knowledge_engine().retrieve(query)
        except Exception as exc:
            logger.error("search_knowledge: retrieval failed: %s", exc)
            return {"error": f"Retrieval failed: {exc}"}

        entries = structured_store.search_knowledge_entries(topic_like=query, limit=5)

        if not result.get("semantic") and not result.get("graph") and not entries:
            return {"error": "No relevant knowledge found for this query."}

        return {
            "semantic_matches": result.get("semantic", []),
            "related_concepts": result.get("graph", []),
            "knowledge_entries": entries,
        }
