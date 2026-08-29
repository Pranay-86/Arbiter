import time

import chromadb
from sentence_transformers import SentenceTransformer
from config.config_loader import cfg
from core.logger import get_logger

logger = get_logger("vector_store")


class VectorStore:
    """
    Persistent semantic vector store backed by ChromaDB + SentenceTransformers.
    All configuration (path, collection, model) is read from settings.yaml.
    """

    def __init__(self):
        persist_path     = cfg.get("memory.persist_path",     "memory_db")
        collection_name  = cfg.get("memory.collection_name",  "arbiter_knowledge")
        embedding_model  = cfg.get("memory.embedding_model",  "BAAI/bge-small-en-v1.5")
        self._query_prefix = cfg.get("memory.embedding_query_prefix", "")

        self._max_entries  = cfg.get("memory.max_entries", 20000)
        self._max_age_days = cfg.get("memory.max_age_days", 0)  # 0 = disabled
        self._prune_every   = cfg.get("memory.prune_check_interval", 200)

        self.client = chromadb.PersistentClient(path=persist_path)
        self.collection = self.client.get_or_create_collection(name=collection_name)
        self.model = SentenceTransformer(embedding_model)
        logger.info("VectorStore ready: collection=%s model=%s", collection_name, embedding_model)

    def add(self, text: str, metadata: dict | None = None):
        # BGE-family models are asymmetric: passages are embedded plain,
        # queries get a retrieval instruction prefix (applied in search()).
        embedding = self.model.encode(text).tolist()
        doc_id    = str(abs(hash(text)))

        metadata = dict(metadata or {})
        metadata.setdefault("ts", time.time())  # needed for age-based pruning

        self.collection.upsert(
            documents=[text],
            embeddings=[embedding],
            metadatas=[metadata],
            ids=[doc_id],
        )

        self._maybe_prune()

    def search(self, query: str, k: int | None = None) -> list[str]:
        if k is None:
            k = cfg.get("memory.retrieval_k", 5)
        query_text = f"{self._query_prefix}{query}" if self._query_prefix else query
        embedding = self.model.encode(query_text).tolist()
        results   = self.collection.query(query_embeddings=[embedding], n_results=k)
        return results.get("documents", [[]])[0]

    # ------------------------------------------------------------------ #
    #  Pruning — the doc's Phase 2 roadmap calls for memory pruning;
    #  without it a long-running deployment grows this collection (and the
    #  embedding lookups against it) without bound.
    # ------------------------------------------------------------------ #

    def _maybe_prune(self):
        """Cheap opportunistic trigger — check every N writes, not every write."""
        try:
            count = self.collection.count()
        except Exception:
            return
        if self._prune_every and count % self._prune_every == 0:
            self.prune()

    def prune(self, max_entries: int | None = None, max_age_days: int | None = None) -> int:
        """
        Delete the oldest entries beyond `max_entries` and/or anything older
        than `max_age_days`. Returns the number of entries deleted.
        Both limits default to the configured values; either can be
        disabled by passing 0.
        """
        max_entries  = self._max_entries if max_entries is None else max_entries
        max_age_days = self._max_age_days if max_age_days is None else max_age_days

        try:
            existing = self.collection.get(include=["metadatas"])
        except Exception as exc:
            logger.warning("Prune: failed to read collection: %s", exc)
            return 0

        ids       = existing.get("ids", [])
        metadatas = existing.get("metadatas", [])
        if not ids:
            return 0

        entries = list(zip(ids, metadatas))
        to_delete = set()

        if max_age_days:
            cutoff = time.time() - max_age_days * 86400
            to_delete.update(
                doc_id for doc_id, meta in entries
                if (meta or {}).get("ts", cutoff) < cutoff
            )

        if max_entries and len(entries) > max_entries:
            # Oldest first; drop however many are over the cap that
            # age-based pruning hasn't already caught.
            remaining = [(i, m) for i, m in entries if i not in to_delete]
            overflow = len(entries) - len(to_delete) - max_entries
            if overflow > 0:
                remaining.sort(key=lambda pair: (pair[1] or {}).get("ts", 0))
                to_delete.update(i for i, _ in remaining[:overflow])

        if to_delete:
            self.collection.delete(ids=list(to_delete))
            logger.info("Pruned %d memory entries (of %d total).", len(to_delete), len(entries))

        return len(to_delete)
