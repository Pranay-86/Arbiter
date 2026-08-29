from pathlib import Path

from tools.tool_base import Tool
from core.logger import get_logger
from knowledge.document_loader import DocumentLoader
from knowledge.citation_extractor import extract_citations
from memory.knowledge_engine import get_shared_knowledge_engine
from memory import structured_store

logger = get_logger("ingest_document")


class IngestDocumentTool(Tool):
    """
    Closes the loop on the roadmap's Phase 1/4 "PDF ingestion -> knowledge
    retrieval" capability: document_loader.py and pdf_reader.py existed
    but nothing ever called them. This tool extracts text from a local
    PDF/txt/md file and feeds it into the KnowledgeEngine (chunk -> summarize
    -> embed -> store in Chroma, extract concepts -> store in the graph),
    so a downloaded paper actually becomes retrievable knowledge instead of
    just a file sitting in papers/.
    """

    name = "ingest_document"
    description = (
        "Extract text from a local document (PDF, .txt, .md) and add it to "
        "Arbiter's persistent knowledge base so it can be retrieved and "
        "referenced in future answers. Use after download_paper, or on any "
        "document the user wants remembered."
    )
    parameters = {
        "path": "string — path to the local PDF/txt/md file to ingest"
    }

    def execute(self, path: str) -> dict:
        file_path = Path(path).expanduser()

        if not file_path.exists():
            return {"error": f"File not found: {file_path}"}

        try:
            text = DocumentLoader().load(str(file_path))
        except ValueError as exc:
            return {"error": str(exc)}
        except Exception as exc:
            logger.error("ingest_document: failed to extract text from %s: %s", file_path, exc)
            return {"error": f"Failed to extract text: {exc}"}

        if not text or not text.strip():
            return {"error": "No extractable text found in document."}

        try:
            get_shared_knowledge_engine().ingest(text, source=str(file_path))
        except Exception as exc:
            logger.error("ingest_document: knowledge ingestion failed: %s", exc)
            return {"error": f"Ingestion failed: {exc}"}

        citations = extract_citations(text)
        if citations:
            structured_store.add_citations(source=str(file_path), citation_texts=citations)

        logger.info("Ingested document into knowledge base: %s (%d citations found)",
                    file_path, len(citations))
        return {
            "status": "ingested",
            "path": str(file_path),
            "chars": len(text),
            "citations_found": len(citations),
        }
