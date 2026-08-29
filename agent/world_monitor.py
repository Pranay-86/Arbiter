"""
World monitor — a standing watch on what is happening, so you don't have to
run six searches to find out.

Scans a set of beats on a rotation, deduplicates against everything already
seen, and files each item under its beat. The briefing view then answers
"what is the world like right now" in one place.

Default beats cover world news, politics, technology, AI, security,
markets, science and job postings; the list is configuration, so it bends
to whatever you actually care about.

Deduplication matters more than coverage here. A feed that shows you the
same story eight times is worse than no feed, so items are keyed by URL and
by a normalised title, and a beat is skipped entirely if it was scanned
recently.
"""

import json
import re
import threading
import time
from pathlib import Path

from config.config_loader import cfg
from core.logger import get_logger
from agent.research_core import Researcher, domain_of
from memory import learned_store

logger = get_logger("world_monitor")

_STATE_PATH = Path("gui_data") / "briefing.json"
_lock = threading.Lock()

DEFAULT_BEATS = [
    {"name": "World news",   "query": "major world news today"},
    {"name": "Politics",     "query": "politics news today major developments"},
    {"name": "Technology",   "query": "technology industry news this week"},
    {"name": "AI",           "query": "artificial intelligence developments this week"},
    {"name": "Security",     "query": "cybersecurity breaches vulnerabilities this week"},
    {"name": "Markets",      "query": "stock market economy news today"},
    {"name": "Science",      "query": "science research breakthroughs this week"},
    {"name": "Jobs",         "query": "tech job market hiring trends this week"},
]


def _normalise_title(title: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", str(title or "").lower()).strip()[:80]


def _load() -> dict:
    try:
        if _STATE_PATH.exists():
            data = json.loads(_STATE_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception as exc:
        logger.warning("Could not read briefing state: %s", exc)
    return {"items": [], "beat_last_run": {}, "seen_urls": [], "seen_titles": []}


def _save(state: dict):
    try:
        _STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        keep = int(cfg.get("learning.briefing_max_items", 400))
        state["items"] = state.get("items", [])[-keep:]
        state["seen_urls"] = state.get("seen_urls", [])[-3000:]
        state["seen_titles"] = state.get("seen_titles", [])[-3000:]
        _STATE_PATH.write_text(json.dumps(state, indent=2, default=str),
                               encoding="utf-8")
    except Exception as exc:
        logger.warning("Could not save briefing state: %s", exc)


def beats() -> list:
    configured = cfg.get("learning.beats", None)
    if configured:
        out = []
        for b in configured:
            if isinstance(b, dict) and b.get("query"):
                out.append({"name": b.get("name", b["query"]), "query": b["query"]})
            elif isinstance(b, str):
                out.append({"name": b, "query": f"{b} news this week"})
        if out:
            return out
    return DEFAULT_BEATS


class WorldMonitor:

    def __init__(self, executor, llm=None):
        self.researcher = Researcher(executor, llm=llm)

    def due_beat(self, state: dict):
        """The beat that has gone longest without a scan, if any is due."""
        interval = float(cfg.get("learning.beat_interval_minutes", 180)) * 60
        last = state.get("beat_last_run", {})
        now = time.time()
        candidates = [b for b in beats()
                      if now - float(last.get(b["name"], 0)) >= interval]
        if not candidates:
            return None
        return min(candidates, key=lambda b: float(last.get(b["name"], 0)))

    def scan(self, beat=None, deadline: float = None) -> dict:
        """Scan one beat. Returns what was added."""
        with _lock:
            state = _load()
        beat = beat or self.due_beat(state)
        if not beat:
            return {"skipped": "no beat is due"}

        logger.info("World monitor: scanning %s", beat["name"])
        seen_urls = set(state.get("seen_urls", []))
        seen_titles = set(state.get("seen_titles", []))
        results = self.researcher.search(beat["query"])
        added = []

        depth = int(cfg.get("learning.briefing_items_per_beat", 5))
        read_full = int(cfg.get("learning.briefing_pages_to_read", 2))

        for result in results:
            if len(added) >= depth:
                break
            if deadline and time.time() > deadline:
                break
            url = result.get("link", "")
            title = result.get("title", "")
            key = _normalise_title(title)
            if not url or url in seen_urls or (key and key in seen_titles):
                continue
            seen_urls.add(url)
            if key:
                seen_titles.add(key)

            summary = result.get("snippet", "")
            # Read the first couple properly; snippets alone are thin.
            if len(added) < read_full:
                text = self.researcher.read(url, max_chars=4000)
                if text:
                    better = self.researcher.summarise(
                        title or beat["name"], text,
                        purpose=f"Summarise this {beat['name'].lower()} item: "
                                f"what happened, who is involved, why it matters.")
                    if better:
                        summary = better

            item = {
                "beat": beat["name"], "title": title, "url": url,
                "source": domain_of(url), "summary": summary, "ts": time.time(),
            }
            added.append(item)
            learned_store.remember(
                topic=f"{beat['name']}: {title}"[:120], content=summary,
                origin="briefing", sources=[url], title=title)

        with _lock:
            state = _load()
            state.setdefault("items", []).extend(added)
            state.setdefault("beat_last_run", {})[beat["name"]] = time.time()
            state["seen_urls"] = list(seen_urls)
            state["seen_titles"] = list(seen_titles)
            _save(state)

        return {"beat": beat["name"], "added": len(added), "items": added}

    def scan_all(self, deadline: float = None) -> dict:
        """Force a scan of every beat — what the 'Refresh briefing' button does."""
        results = []
        for beat in beats():
            if deadline and time.time() > deadline:
                break
            results.append(self.scan(beat=beat, deadline=deadline))
        return {"scanned": len(results), "results": results}


# --------------------------------------------------------------------- #
#  Reading the briefing
# --------------------------------------------------------------------- #

def briefing(hours: float = 24.0, beat: str = "") -> dict:
    """Everything filed in the last `hours`, grouped by beat."""
    state = _load()
    cutoff = time.time() - hours * 3600
    items = [i for i in state.get("items", [])
             if float(i.get("ts", 0)) >= cutoff and (not beat or i.get("beat") == beat)]
    grouped = {}
    for item in sorted(items, key=lambda i: -float(i.get("ts", 0))):
        grouped.setdefault(item.get("beat", "Other"), []).append(item)
    return {
        "hours": hours,
        "total": len(items),
        "beats": grouped,
        "last_run": state.get("beat_last_run", {}),
        "available_beats": [b["name"] for b in beats()],
    }
