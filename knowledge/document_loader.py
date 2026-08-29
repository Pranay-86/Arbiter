from knowledge.pdf_reader import PDFReader


class DocumentLoader:
    """
    Extracts plain text from a document so it can be handed to
    KnowledgeEngine.ingest(). Supports PDF (via PyMuPDF) and plain text
    files; extend here as more formats are needed.
    """

    def __init__(self):
        self.pdf_reader = PDFReader()

    def load(self, file_path: str) -> str:
        lower = file_path.lower()

        if lower.endswith(".pdf"):
            return self.pdf_reader.extract_text(file_path)

        if lower.endswith((".txt", ".md")):
            with open(file_path, "r", encoding="utf-8", errors="replace") as f:
                return f.read()

        raise ValueError(f"Unsupported document format: {file_path}")