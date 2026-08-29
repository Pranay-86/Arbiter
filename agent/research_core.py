"""
Shared research primitives.

Missions, the world monitor and link ingestion all do the same four things
in different rhythms: search, read, understand, remember. Those live here so
the three features differ only in *what* they pursue and *when*, not in how
they read a page.

Every tool call goes through the normal `ToolExecutor`, so the policy
engine, filesystem jail, audit log and transaction journal apply to
background work exactly as they do to a typed request.
"""

import re
import time
from urllib.parse import urlparse

from config.config_loader import cfg
from core.logger import get_logger
from memory import learned_store

logger = get_logger("research_core")

_SUMMARY_REFUSALS = ("llm request failed", "couldn't reach the language",
                     "model spent its whole token")


class Researcher:
    """Search/read/summarise, wired to one executor and one model."""

    def __init__(self, executor, llm=None):
        self.executor = executor
        self.llm = llm

    # ---- plumbing ---------------------------------------------------- #

    def call(self, tool, **params):
        """One tool call; returns data or None. Never raises."""
        try:
            result = self.executor.execute(tool, params)
        except Exception as exc:
            logger.warning("Tool %s raised: %s", tool, exc)
            return None
        if result.get("status") != "success":
            logger.info("%s failed: %s", tool, result.get("error"))
            return None
        return result.get("data")

    # ---- search ------------------------------------------------------ #

    def search(self, query: str, scholarly: bool = False) -> list:
        """
        Returns [{title, link, snippet}]. `scholarly` prefers arXiv, which
        is the difference between "read a blog about transformers" and
        "read the papers".
        """
        results = []
        if scholarly:
            papers = self.call("search_arxiv", query=query)
            for p in papers or []:
                if isinstance(p, dict):
                    results.append({
                        "title": p.get("title", ""),
                        "link": p.get("link") or p.get("url") or p.get("pdf", ""),
                        "snippet": p.get("summary") or p.get("abstract") or p.get("snippet", ""),
                    })
        web = self.call("search_web", query=query)
        for r in web or []:
            if isinstance(r, dict):
                results.append({
                    "title": r.get("title", ""),
                    "link": r.get("link") or r.get("url", ""),
                    "snippet": r.get("snippet") or r.get("body", ""),
                })
        return results

    def read(self, url: str, max_chars: int = 6000) -> str:
        page = self.call("read_webpage", url=url)
        if isinstance(page, dict):
            return str(page.get("content", ""))[:max_chars]
        if isinstance(page, str):
            return page[:max_chars]
        return ""

    # ---- understanding ----------------------------------------------- #

    def _ask(self, prompt: str, fallback: str = "") -> str:
        if not self.llm:
            return fallback
        try:
            answer = (self.llm.chat(prompt) or "").strip()
        except Exception as exc:
            logger.warning("LLM call failed: %s", exc)
            return fallback
        low = answer.lower()
        if not answer or any(m in low for m in _SUMMARY_REFUSALS):
            return fallback
        return answer

    def summarise(self, topic: str, text: str, purpose: str = "") -> str:
        """Turn raw page text into something worth keeping."""
        if not text.strip():
            return ""
        instruction = purpose or (
            f"Summarise what is genuinely worth remembering about \"{topic}\".")
        prompt = (
            f"{instruction}\n\n"
            "Rules: state facts directly, no preamble, no 'this article "
            "discusses'. Four sentences at most. If the text contains "
            "nothing substantive on the subject, reply exactly NOTHING.\n\n"
            f"{text[:4000]}")
        answer = self._ask(prompt, fallback=text[:400].strip())
        if answer.upper().startswith("NOTHING"):
            return ""
        return answer[:1500]

    def synthesise(self, topic: str, findings: list, question: str = "") -> str:
        """
        Combine many findings into a report section.

        This is what makes a mission a *report* rather than a pile of
        snippets — the thing the user actually asked for.
        """
        if not findings:
            return ""
        body = "\n\n".join(
            f"[{i+1}] {f.get('title','')}\n{f.get('summary') or f.get('snippet','')}"
            for i, f in enumerate(findings[:20]))
        prompt = (
            f"You have been researching: {topic}\n\n"
            f"{question or 'Write a briefing on what the current work in this area looks like.'}\n\n"
            "Use ONLY the findings below. Be specific — name approaches, "
            "systems, groups and numbers where they appear. Say plainly "
            "where the findings disagree or are thin. Do not invent "
            "anything not present below. Use markdown headings and bullets.\n\n"
            f"FINDINGS:\n{body}")
        return self._ask(prompt, fallback="")

    def open_questions(self, topic: str, findings: list) -> list:
        """What to pursue next — makes a long mission compound rather than repeat."""
        if not findings or not self.llm:
            return []
        titles = "\n".join(f"- {f.get('title','')}" for f in findings[:15])
        answer = self._ask(
            f"Researching \"{topic}\", these sources have been read:\n{titles}\n\n"
            "List up to 4 specific follow-up search queries that would fill "
            "the biggest remaining gaps. One per line, no numbering, no "
            "commentary — just the queries.", fallback="")
        queries = [q.strip(" -•\t") for q in answer.splitlines() if q.strip()]
        return [q for q in queries if 3 < len(q) < 120][:4]

    # ---- the unit of work -------------------------------------------- #

    def study(self, topic: str, query: str = None, scholarly: bool = False,
              max_pages: int = 3, deadline: float = None,
              seen_urls: set = None, origin: str = "curiosity") -> list:
        """
        Search a query, read the most promising pages, summarise each, and
        remember them. Returns the findings.
        """
        seen = seen_urls if seen_urls is not None else set()
        findings = []
        results = self.search(query or topic, scholarly=scholarly)
        if not results:
            return findings

        for result in results:
            if deadline and time.time() > deadline:
                break
            if len(findings) >= max_pages:
                break
            url = result.get("link", "")
            if not url or url in seen:
                continue
            seen.add(url)

            text = self.read(url)
            summary = self.summarise(topic, text or result.get("snippet", ""))
            if not summary:
                continue

            finding = {
                "topic": topic,
                "title": result.get("title") or url,
                "url": url,
                "snippet": result.get("snippet", ""),
                "summary": summary,
                "ts": time.time(),
            }
            findings.append(finding)
            learned_store.remember(
                topic=topic, content=summary, origin=origin,
                sources=[url], title=finding["title"])
        return findings


# --------------------------------------------------------------------- #
#  Helpers used across features
# --------------------------------------------------------------------- #

def domain_of(url: str) -> str:
    try:
        return (urlparse(url).netloc or "").lower().replace("www.", "")
    except Exception:
        return ""


def is_trusted(url: str) -> bool:
    """
    True if the URL is on the configured trusted-source list.

    An empty list means "trust anything", which is the single-user default;
    populating `learning.trusted_domains` turns link ingestion into an
    allowlist — appropriate when the folder is shared or synced.
    """
    trusted = [str(d).lower().strip() for d in
               (cfg.get("learning.trusted_domains", []) or []) if str(d).strip()]
    if not trusted:
        return True
    host = domain_of(url)
    return any(host == d or host.endswith("." + d) for d in trusted)


_URL_RE = re.compile(r"https?://[^\s<>\"'\)\]]+")


def extract_urls(text: str) -> list:
    """Every URL in a blob of text, de-duplicated, order preserved."""
    seen, out = set(), []
    for match in _URL_RE.finditer(text or ""):
        url = match.group(0).rstrip(".,;:)")
        if url not in seen:
            seen.add(url)
            out.append(url)
    return out


def safe_filename(text: str, max_len: int = 60) -> str:
    """A filename that Windows will actually accept."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", str(text or "untitled"))
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    return (cleaned[:max_len] or "untitled")
