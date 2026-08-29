"""
Standing interests, cross-referencing and contradiction detection.

Three capabilities that share one idea: what Arbiter already knows should
change how it reads what it finds next. A finding filed in isolation is a
bookmark; a finding checked against everything prior is knowledge.

  **Standing interests** — "tell me whenever something significant happens
  with EEG emotion recognition." A persistent watch rather than a one-off
  mission. Checked on a rotation; only genuinely new material raises a
  notification.

  **Cross-referencing** — when something new arrives, find what it relates
  to in what you have already read, so the answer is "this follows on from
  the cross-subject review you looked at" rather than an isolated fact.

  **Contradiction detection** — flag when a new source disagrees with
  something already stored. This is the one most tools skip, and it is the
  one that matters most for research: quietly accumulating two incompatible
  claims is worse than having neither.
"""

import json
import re
import threading
import time
from pathlib import Path

from config.config_loader import cfg
from core.logger import get_logger
from memory import learned_store

logger = get_logger("interests")

_PATH = Path("gui_data") / "interests.json"
_lock = threading.Lock()

# Cheap signals that two statements may be at odds. Used to *shortlist*
# candidates for the model to judge — not to decide anything alone.
_OPPOSITION = [
    ("increase", "decrease"), ("improves", "worsens"), ("higher", "lower"),
    ("outperforms", "underperforms"), ("effective", "ineffective"),
    ("supports", "refutes"), ("confirms", "contradicts"),
    ("safe", "unsafe"), ("rises", "falls"), ("grows", "shrinks"),
    ("accurate", "inaccurate"), ("significant", "insignificant"),
]
_NEGATION = re.compile(r"\b(no|not|never|fails? to|cannot|does ?n'?t|un\w+)\b",
                       re.IGNORECASE)


# --------------------------------------------------------------------- #
#  Standing interests
# --------------------------------------------------------------------- #

def _load() -> list:
    try:
        if _PATH.exists():
            data = json.loads(_PATH.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
    except Exception as exc:
        logger.warning("Could not read interests: %s", exc)
    return []


def _save(items: list):
    try:
        _PATH.parent.mkdir(parents=True, exist_ok=True)
        _PATH.write_text(json.dumps(items, indent=2, default=str), encoding="utf-8")
    except Exception as exc:
        logger.warning("Could not save interests: %s", exc)


def add(topic: str, note: str = "") -> dict:
    topic = (topic or "").strip()
    if not topic:
        return {"error": "an interest needs a topic"}
    with _lock:
        items = _load()
        for existing in items:
            if existing["topic"].lower() == topic.lower():
                existing["active"] = True
                _save(items)
                return existing
        interest = {
            "id": f"i{int(time.time())}{abs(hash(topic)) % 1000:03d}",
            "topic": topic, "note": note, "active": True,
            "created": time.time(), "last_checked": 0.0,
            "seen_urls": [], "hits": 0,
        }
        items.append(interest)
        _save(items)
    logger.info("Watching %r", topic)
    return interest


def remove(topic_or_id: str) -> bool:
    key = (topic_or_id or "").lower().strip()
    with _lock:
        items = _load()
        for item in items:
            if item["id"] == topic_or_id or item["topic"].lower() == key:
                item["active"] = False
                _save(items)
                return True
    return False


def all_interests(active_only=True) -> list:
    return [i for i in _load() if i.get("active", True) or not active_only]


def due_interest():
    """The watched topic that has gone longest without a check."""
    interval = float(cfg.get("learning.interest_interval_minutes", 360)) * 60
    now = time.time()
    candidates = [i for i in all_interests()
                  if now - float(i.get("last_checked", 0)) >= interval]
    return min(candidates, key=lambda i: float(i.get("last_checked", 0))) \
        if candidates else None


def _update(interest_id: str, **fields):
    with _lock:
        items = _load()
        for item in items:
            if item.get("id") == interest_id:
                item.update(fields)
                break
        _save(items)


# --------------------------------------------------------------------- #
#  Cross-referencing
# --------------------------------------------------------------------- #

_WORD = re.compile(r"[a-z][a-z0-9+#-]{3,}")
_COMMON = {
    "this", "that", "with", "from", "have", "which", "were", "their", "they",
    "these", "those", "than", "then", "such", "also", "been", "more", "most",
    "using", "used", "based", "study", "studies", "results", "paper", "papers",
    "research", "approach", "method", "methods", "data", "model", "models",
}


def _keywords(text: str) -> set:
    return {w for w in _WORD.findall(str(text or "").lower())
            if w not in _COMMON}


def related(text: str, topic: str = "", limit: int = 4, exclude_url: str = "") -> list:
    """
    What already-known findings does this connect to?

    Keyword overlap rather than embeddings: this runs on every finding in a
    background loop, and a cheap deterministic pass that never surprises
    anyone beats an expensive one here. Semantic recall is still available
    through the vector store for the conversational path.
    """
    topic_words = _keywords(topic)
    needle = _keywords(f"{topic} {text}")
    if len(needle) < 2:
        return []
    scored = []
    for entry in learned_store.recent(limit=400):
        if exclude_url and exclude_url in (entry.get("sources") or []):
            continue
        entry_topic = _keywords(entry.get("topic", ""))
        hay = entry_topic | _keywords(entry.get("content", ""))
        if not hay:
            continue
        overlap = needle & hay
        # Two shared terms is the floor. Real summaries are three or four
        # sentences, so demanding three overlaps found nothing at all --
        # the first version of this returned zero matches on genuinely
        # related EEG findings. A shared *subject* word counts for more
        # than a shared body word, so a topic hit alone is enough.
        subject_hit = bool(topic_words & entry_topic)
        if len(overlap) < 2 and not subject_hit:
            continue
        score = len(overlap) / (len(needle | hay) ** 0.5)
        if subject_hit:
            score += 0.5
        scored.append((score, overlap or (topic_words & entry_topic), entry))
    scored.sort(key=lambda x: -x[0])
    return [{
        "topic": e.get("topic"), "origin": e.get("origin"),
        "sources": (e.get("sources") or [])[:1],
        "shared": sorted(ov)[:6],
        "excerpt": (e.get("content") or "")[:220],
    } for _, ov, e in scored[:limit]]


# --------------------------------------------------------------------- #
#  Contradiction detection
# --------------------------------------------------------------------- #

def _has_word(text: str, word: str) -> bool:
    """Word-boundary match: 'effective' must not match inside 'ineffective'."""
    return re.search(rf"\b{re.escape(word)}\w{{0,3}}\b", text) is not None


def _looks_opposed(a: str, b: str) -> bool:
    """
    Cheap signal that two texts may disagree. Used only to RANK candidates,
    and as the sole judge when no model is available.

    Substring matching was wrong here: "effective" occurs inside
    "ineffective", so an opposing pair matched itself and the signal
    cancelled out. Word boundaries fix that.
    """
    la, lb = str(a or "").lower(), str(b or "").lower()
    for x, y in _OPPOSITION:
        if (_has_word(la, x) and _has_word(lb, y)) or \
           (_has_word(la, y) and _has_word(lb, x)):
            return True
    return bool(_NEGATION.search(la)) != bool(_NEGATION.search(lb))


def find_contradictions(new_text: str, topic: str, llm=None,
                        limit: int = 3) -> list:
    """
    Check a new finding against what is already stored.

    Two stages on purpose. A keyword/negation heuristic shortlists
    candidates cheaply; the model then judges only those. Asking a model to
    compare every new finding against four hundred stored ones would be
    both slow and, on a local 20B, unreliable.
    """
    nearby = related(new_text, topic, limit=8)
    if not nearby:
        return []

    # Rank by how opposed the language looks, but do NOT discard on it when
    # a model is available. The heuristic exists to save LLM calls, not to
    # make the decision -- pre-filtering on it threw away real conflicts
    # before the model could see them, which defeats the whole feature.
    nearby.sort(key=lambda c: not _looks_opposed(new_text, c.get("excerpt", "")))

    if not llm:
        candidates = [c for c in nearby
                      if _looks_opposed(new_text, c.get("excerpt", ""))]
        if not candidates:
            return []
        # Without a model, report the shortlist as *possible* conflicts and
        # say so — better than silently dropping them.
        return [{"topic": c["topic"], "prior": c["excerpt"],
                 "confidence": "possible",
                 "why": "opposing language on a shared subject",
                 "sources": c.get("sources", [])}
                for c in candidates[:limit]]

    found = []
    for candidate in nearby[:max(limit, 3)]:
        prompt = (
            "Do these two statements about the same subject actually "
            "contradict each other?\n\n"
            f"EARLIER: {candidate['excerpt']}\n\n"
            f"NEW: {str(new_text)[:600]}\n\n"
            "Answer on one line: 'YES: <what disagrees, in one sentence>' "
            "or 'NO'. Different emphasis, scope or wording is NOT a "
            "contradiction — only a genuine factual conflict is.")
        try:
            answer = (llm.chat(prompt) or "").strip()
        except Exception as exc:
            logger.warning("Contradiction check failed: %s", exc)
            continue
        if answer.upper().startswith("YES"):
            found.append({
                "topic": candidate["topic"],
                "prior": candidate["excerpt"],
                "confidence": "likely",
                "why": answer.split(":", 1)[-1].strip()[:300],
                "sources": candidate.get("sources", []),
            })
    return found


# --------------------------------------------------------------------- #
#  Checking a watched topic
# --------------------------------------------------------------------- #

class InterestWatcher:

    def __init__(self, researcher, llm=None):
        self.researcher = researcher
        self.llm = llm

    def check(self, interest=None, deadline=None) -> dict:
        interest = interest or due_interest()
        if not interest:
            return {"skipped": "no interest is due"}

        topic = interest["topic"]
        logger.info("Checking watched topic %r", topic)
        seen = set(interest.get("seen_urls", []))
        before = len(seen)

        findings = self.researcher.study(
            topic=topic, query=f"{topic} latest developments",
            max_pages=int(cfg.get("learning.interest_pages", 3)),
            deadline=deadline, seen_urls=seen, origin="interest")

        notable, conflicts = [], []
        for finding in findings:
            links = related(finding.get("summary", ""), topic,
                            exclude_url=finding.get("url", ""))
            clash = find_contradictions(finding.get("summary", ""), topic,
                                        llm=self.llm)
            finding["related"] = links
            finding["contradictions"] = clash
            conflicts.extend(clash)
            notable.append(finding)

        _update(interest["id"], last_checked=time.time(),
                seen_urls=list(seen),
                hits=int(interest.get("hits", 0)) + len(notable))

        if notable:
            from core import notifications
            headline = notable[0].get("title", topic)
            summary = f"{len(notable)} new item{'s' if len(notable) > 1 else ''} on {topic}"
            if conflicts:
                summary += f" · {len(conflicts)} possible contradiction" \
                           f"{'s' if len(conflicts) > 1 else ''}"
            body_parts = []
            for f in notable:
                body_parts.append(f"### {f.get('title','')}\n{f.get('summary','')}")
                if f.get("related"):
                    body_parts.append("Relates to what you already read: "
                                      + ", ".join(r["topic"] for r in f["related"][:3]))
                for c in f.get("contradictions", []):
                    body_parts.append(f"**Possible conflict** with "
                                      f"\"{c['topic']}\": {c['why']}")
            notifications.push(
                kind="interest", title=f"Update on {topic}",
                summary=summary, body="\n\n".join(body_parts),
                ref=interest["id"], actions=["view", "later"])

        return {"topic": topic, "new_items": len(notable),
                "contradictions": len(conflicts),
                "urls_before": before, "urls_after": len(seen)}
