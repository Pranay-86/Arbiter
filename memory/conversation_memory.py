from memory.vector_store import VectorStore
from memory import structured_store
from config.config_loader import cfg
from core.logger import get_logger

logger = get_logger("conversation_memory")


class ConversationMemory:
    """
    Stores and retrieves conversation turns.

    Semantic recall (used to inject relevant past context into prompts)
    goes through the Chroma-backed VectorStore. Every turn is also written
    to the SQLite structured store so exact chronological history can be
    browsed/queried without relying on similarity search.
    """

    def __init__(self):
        self.store    = VectorStore()
        self._identity = cfg.get("models.identity_name", "Arbiter")

    def add(self, user: str, assistant: str):
        text = f"User: {user}\n{self._identity}: {assistant}"
        self.store.add(text=text, metadata={"type": "conversation"})
        structured_store.add_conversation_turn(user, assistant)

    def retrieve(self, query: str, k: int | None = None) -> list[str]:
        k = k or cfg.get("memory.retrieval_k", 5)
        return self.store.search(query, k=k)

    def recent(self, limit: int = 5) -> list:
        """Exact chronological history (not similarity-based)."""
        return structured_store.recent_conversations(limit=limit)
