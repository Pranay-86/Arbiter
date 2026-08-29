from memory.knowledge_graph import KnowledgeGraph
from memory.knowledge_extractor import KnowledgeExtractor
from memory import structured_store
from config.config_loader import cfg
from core.logger import get_logger

logger = get_logger("knowledge_engine")


class KnowledgeEngine:
    """
    Hybrid retrieval engine combining semantic vector search with a
    concept-level knowledge graph.
    """

    def __init__(self, llm, vector_store):
        self.llm   = llm
        self.store = vector_store
        self.graph = KnowledgeGraph()
        self.extractor = KnowledgeExtractor(llm)

    # ------------------------------------------------------------------ #
    #  Ingestion                                                           #
    # ------------------------------------------------------------------ #

    def ingest(self, content: str, source: str):
        chunks = self._chunk(content)
        for chunk in chunks:
            summary = self._summarize(chunk)
            self.store.add(text=summary, metadata={"source": source})

            structured = self.extractor.extract(chunk)
            for concept in structured["concepts"]:
                self.graph.add_node(concept)
            for rel in structured["relations"]:
                self.graph.add_edge(rel["source"], rel["relation"], rel["target"])

            # Persist in the documented Phase 6 knowledge-entry format
            # (topic / source / summary / timestamp) for browsable, non-vector recall.
            topic = structured["concepts"][0] if structured["concepts"] else source
            structured_store.add_knowledge_entry(topic=topic, summary=summary, source=source)

        logger.info("Ingested %d chunks from %s", len(chunks), source)

    # ------------------------------------------------------------------ #
    #  Retrieval                                                           #
    # ------------------------------------------------------------------ #

    def retrieve(self, query: str) -> dict:
        k        = cfg.get("memory.retrieval_k", 5)
        semantic = self.store.search(query, k=k)

        graph_data = []
        for doc in semantic:
            graph_data.extend(self.graph.get_related(doc))

        return {"semantic": semantic, "graph": graph_data}

    # ------------------------------------------------------------------ #
    #  Helpers                                                             #
    # ------------------------------------------------------------------ #

    def _chunk(self, text: str) -> list[str]:
        size = cfg.get("memory.chunk_size", 500)
        return [text[i:i + size] for i in range(0, len(text), size)]

    def _summarize(self, text: str) -> str:
        return self.llm.chat(f"Summarize concisely:\n{text[:1000]}")


# ---------------------------------------------------------------------- #
#  Shared accessor
# ---------------------------------------------------------------------- #
#
# Tools are stateless (Tool.execute(**kwargs) has no constructor-injected
# dependencies — see tools/loader.py's auto-discovery, which instantiates
# every Tool subclass with no args). To let a tool (ingest_document) reach
# the knowledge engine without a full dependency-injection rework, expose
# a lazily-constructed process-wide singleton here. It shares the same
# on-disk Chroma collection as AgentLoop's own KnowledgeEngine instance
# (VectorStore is disk-backed, so multiple instances stay consistent),
# at the cost of loading the embedding model into memory twice. Revisit
# with a proper service container in the Phase B restructure.

_shared_engine = None


def get_shared_knowledge_engine():
    global _shared_engine
    if _shared_engine is None:
        from models.llm_router import LLMRouter
        from memory.vector_store import VectorStore
        _shared_engine = KnowledgeEngine(LLMRouter(), VectorStore())
        logger.info("Constructed shared KnowledgeEngine instance for tool use.")
    return _shared_engine
