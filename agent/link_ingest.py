"""
Link folder ingestion — read a folder of saved links, keep what's in them.

Drop a file of URLs (a .txt, .md, .url, or an exported bookmark list) into
a folder on your Desktop. While idle, Arbiter fetches each one, extracts
the content, writes a Word document containing **both** the source text and
what it understood from it, and files the result in memory so ordinary chat
can recall it.

Both halves are kept deliberately: the extract is what the page actually
said, the summary is what Arbiter made of it. A summary alone is not
trustworthy enough to be the only record of a source you chose to save.

Processed URLs are remembered, so the folder can accumulate without the
same page being read twice.
"""

import json
import threading
import time
from pathlib import Path

from config.config_loader import cfg
from core.docx_writer import DocxBuilder
from core.logger import get_logger
from agent.research_core import (Researcher, extract_urls, is_trusted,
                                 safe_filename, domain_of)
from memory import learned_store

logger = get_logger("link_ingest")

_STATE_PATH = Path("gui_data") / "link_ingest.json"
_lock = threading.Lock()

_READABLE = (".txt", ".md", ".url", ".csv", ".html", ".htm", ".list")


def links_dir() -> Path:
    configured = cfg.get("learning.links_dir", "")
    path = Path(configured).expanduser() if configured else \
        Path.home() / "Desktop" / "Arbiter Links"
    return path


def output_dir() -> Path:
    configured = cfg.get("learning.links_output_dir", "")
    path = Path(configured).expanduser() if configured else \
        Path.home() / "Desktop" / "Arbiter Reading"
    return path


def _load() -> dict:
    try:
        if _STATE_PATH.exists():
            data = json.loads(_STATE_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception as exc:
        logger.warning("Could not read link-ingest state: %s", exc)
    return {"processed": {}, "failed": {}}


def _save(state: dict):
    try:
        _STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        _STATE_PATH.write_text(json.dumps(state, indent=2, default=str),
                               encoding="utf-8")
    except Exception as exc:
        logger.warning("Could not save link-ingest state: %s", exc)


def pending_urls() -> list:
    """Every URL in the watched folder that hasn't been read yet."""
    folder = links_dir()
    if not folder.exists():
        return []
    state = _load()
    processed = set(state.get("processed", {}))
    failed = state.get("failed", {})

    urls, seen = [], set()
    for path in sorted(folder.iterdir()):
        if not path.is_file() or path.suffix.lower() not in _READABLE:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except Exception as exc:
            logger.warning("Could not read %s: %s", path.name, exc)
            continue
        for url in extract_urls(text):
            if url in seen or url in processed:
                continue
            # Give up on a URL after repeated failures rather than retrying
            # it every idle cycle forever.
            if int(failed.get(url, 0)) >= 3:
                continue
            if not is_trusted(url):
                logger.info("Link ingest: %s is not on the trusted list", domain_of(url))
                continue
            seen.add(url)
            urls.append({"url": url, "file": path.name})
    return urls


class LinkIngestor:

    def __init__(self, executor, llm=None):
        self.researcher = Researcher(executor, llm=llm)

    def ingest_one(self, url: str, source_file: str = "") -> dict:
        """Fetch, extract, summarise, write a .docx, and remember it."""
        logger.info("Link ingest: reading %s", url)
        text = self.researcher.read(url, max_chars=int(
            cfg.get("learning.links_max_chars", 20000)))
        if not text.strip():
            with _lock:
                state = _load()
                state.setdefault("failed", {})[url] = int(
                    state.get("failed", {}).get(url, 0)) + 1
                _save(state)
            return {"url": url, "ok": False, "error": "no readable content"}

        title = self._title_for(url, text)
        summary = self.researcher.summarise(
            title, text,
            purpose=f"Summarise this page ({url}). Capture the substance a "
                    f"reader saved it for, not a description of the page.")

        doc_path = self._write_docx(url, title, summary, text, source_file)

        learned_store.remember(
            topic=title, content=summary or text[:800], origin="links",
            sources=[url], title=title,
            extra={"document": doc_path, "from_file": source_file})

        with _lock:
            state = _load()
            state.setdefault("processed", {})[url] = {
                "ts": time.time(), "title": title,
                "document": doc_path, "from_file": source_file}
            state.get("failed", {}).pop(url, None)
            _save(state)

        return {"url": url, "ok": True, "title": title, "document": doc_path}

    def _title_for(self, url: str, text: str) -> str:
        """First substantial line, else the domain — good enough for a filename."""
        for line in text.splitlines():
            line = line.strip()
            if 12 <= len(line) <= 120:
                return line
        return domain_of(url) or url[:60]

    def _write_docx(self, url, title, summary, text, source_file) -> str:
        doc = DocxBuilder(title)
        doc.paragraph(f"Saved from {url}", quiet=True)
        doc.paragraph(
            f"Read {time.strftime('%d %B %Y at %H:%M')}"
            + (f" · listed in {source_file}" if source_file else ""), quiet=True)
        doc.link(url, url)

        if summary:
            doc.heading("What this says")
            doc.markdown(summary)

        doc.heading("Full text as captured")
        # Both halves kept on purpose: the summary is interpretation, this
        # is the record.
        for para in [p.strip() for p in text.split("\n") if p.strip()][:400]:
            doc.paragraph(para)

        try:
            return doc.save(self._unique_path(output_dir(), title, url))
        except Exception as exc:
            logger.warning("Could not write document for %s: %s", url, exc)
            return ""

    @staticmethod
    def _unique_path(folder: Path, title: str, url: str) -> Path:
        """
        A filename that cannot silently clobber an earlier document.

        Titles are derived from page content, so two pages with nothing
        extractable both fall back to the bare domain — and the second
        overwrote the first, losing a document the user had explicitly
        saved. Names now disambiguate rather than collide.
        """
        base = safe_filename(title)
        candidate = folder / f"{base}.docx"
        if not candidate.exists():
            return candidate
        # Prefer a stable, meaningful suffix (the URL's own tail) over a
        # counter, so re-reading the same page reuses its filename.
        tail = safe_filename(url.rstrip("/").split("/")[-1], max_len=30)
        if tail and tail.lower() not in base.lower():
            candidate = folder / f"{base} - {tail}.docx"
            if not candidate.exists():
                return candidate
        for n in range(2, 500):
            candidate = folder / f"{base} ({n}).docx"
            if not candidate.exists():
                return candidate
        return folder / f"{base} - {abs(hash(url)) % 10**8}.docx"

    def run(self, limit: int = None, deadline: float = None) -> dict:
        """Process pending links. Returns what was done."""
        limit = limit or int(cfg.get("learning.links_per_session", 5))
        pending = pending_urls()
        if not pending:
            return {"skipped": "no new links", "folder": str(links_dir())}

        done, failed = [], []
        for item in pending[:limit]:
            if deadline and time.time() > deadline:
                break
            outcome = self.ingest_one(item["url"], item.get("file", ""))
            (done if outcome.get("ok") else failed).append(outcome)
        return {"processed": len(done), "failed": len(failed),
                "documents": [d.get("document") for d in done],
                "remaining": max(0, len(pending) - len(done) - len(failed)),
                "output_folder": str(output_dir())}


def status() -> dict:
    state = _load()
    processed = state.get("processed", {})
    return {
        "links_folder": str(links_dir()),
        "folder_exists": links_dir().exists(),
        "output_folder": str(output_dir()),
        "processed_count": len(processed),
        "pending_count": len(pending_urls()),
        "recent": sorted(
            ({"url": u, **v} for u, v in processed.items()),
            key=lambda x: -float(x.get("ts", 0)))[:20],
    }
