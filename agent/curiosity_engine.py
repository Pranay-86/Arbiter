"""
Background work coordinator (Phase 7, redesigned).

The first version researched whatever words appeared often in your chat
history. That produced trivia — the project owner's verdict was "pretty
much useless information", which was fair. Frequency is not interest.

This version does directed work, in priority order:

    1. an active research mission   — you asked for it, it wins
    2. unread links in your folder  — you saved them, so you want them read
    3. a world-monitor beat that is due
    4. only then, a knowledge gap of its own choosing

Each idle cycle advances exactly one of these. Nothing here is capped by an
arbitrary daily budget: a mission's budget is the duration *you* set, and
the other work is naturally bounded by how much there is to do. The only
limits left are the ones that stop a runaway loop — pages per query, items
per beat — not ones that stop useful work.
"""

import json
import re
import time
from pathlib import Path

from config.config_loader import cfg
from core.logger import get_logger
from agent import missions as mission_store
from agent.link_ingest import LinkIngestor, pending_urls
from agent.missions import MissionRunner
from agent.research_core import Researcher
from agent.world_monitor import WorldMonitor
from memory import learned_store, structured_store

logger = get_logger("curiosity")

_STATE_PATH = Path("gui_data") / "curiosity_state.json"

_STOPWORDS = {
    "the", "and", "for", "with", "this", "that", "from", "your", "you",
    "how", "what", "why", "when", "where", "can", "could", "would", "should",
    "please", "file", "files", "folder", "desktop", "open", "write", "run",
    "make", "create", "show", "tell", "give", "find", "search", "help",
    "python", "script", "code", "command", "arbiter", "thing", "something",
    "about", "into", "onto", "just", "like", "need", "want", "have", "does",
}


class CuriosityEngine:
    """One unit of background work per `run()` call."""

    def __init__(self, tool_executor, llm=None):
        self.executor = tool_executor
        self.llm = llm
        self.researcher = Researcher(tool_executor, llm=llm)
        self.missions = MissionRunner(tool_executor, llm=llm)
        self.monitor = WorldMonitor(tool_executor, llm=llm)
        self.links = LinkIngestor(tool_executor, llm=llm)
        self.state = self._load_state()

    # ---- state -------------------------------------------------------- #

    def _load_state(self) -> dict:
        try:
            if _STATE_PATH.exists():
                data = json.loads(_STATE_PATH.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
        except Exception as exc:
            logger.warning("Could not read curiosity state: %s", exc)
        return {"studied": [], "last_activity": {}}

    def _save_state(self):
        try:
            _STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
            self.state["studied"] = self.state.get("studied", [])[-300:]
            _STATE_PATH.write_text(json.dumps(self.state, indent=2),
                                   encoding="utf-8")
        except Exception as exc:
            logger.warning("Could not save curiosity state: %s", exc)

    def _note(self, activity: str):
        self.state.setdefault("last_activity", {})[activity] = time.time()

    # ---- self-directed topics (now the LAST resort, not the only mode) - #

    def find_gaps(self, limit=5) -> list:
        try:
            conversations = structured_store.recent_conversations(limit=100)
        except Exception:
            return []
        known = set()
        try:
            known = {str(e.get("topic", "")).lower()
                     for e in structured_store.search_knowledge_entries(limit=500)}
        except Exception:
            pass
        studied = {s.lower() for s in self.state.get("studied", [])}
        counts = {}
        for turn in conversations:
            text = str(turn.get("user_message", ""))
            for phrase in re.findall(
                    r"\b[A-Z][a-zA-Z0-9+#.]{2,}(?:\s+[A-Z][a-zA-Z0-9+#.]{2,})*", text):
                key = phrase.strip()
                if len(key) > 3 and key.lower() not in _STOPWORDS:
                    counts[key] = counts.get(key, 0) + 2
            for word in re.findall(r"\b[a-zA-Z][a-zA-Z0-9+#.-]{3,}\b", text):
                key = word.lower()
                if key not in _STOPWORDS and len(key) >= 4:
                    counts[key] = counts.get(key, 0) + 1

        out = []
        for topic, count in sorted(counts.items(), key=lambda kv: -kv[1]):
            low = topic.lower()
            if count < 2 or low in studied:
                continue
            if any(low in k or k in low for k in known if k):
                continue
            out.append(topic)
            if len(out) >= limit:
                break
        return out

    def seed_topics(self) -> list:
        seeds = cfg.get("curiosity.seed_topics", []) or []
        studied = {s.lower() for s in self.state.get("studied", [])}
        return [s for s in seeds if str(s).lower() not in studied]

    def pick_topics(self, count=1) -> list:
        topics = self.find_gaps(limit=count)
        if len(topics) < count:
            for seed in self.seed_topics():
                if seed not in topics:
                    topics.append(seed)
                if len(topics) >= count:
                    break
        return topics[:count]

    # ---- the coordinator ---------------------------------------------- #

    def run(self) -> dict:
        """
        Advance whichever piece of background work matters most right now.
        Never raises — a crashing background job is worse than a idle one.
        """
        if not cfg.get("curiosity.enabled", False):
            return {"skipped": "background work is disabled"}

        try:
            # 1. A mission the user asked for outranks everything.
            if mission_store.active_mission():
                self._note("mission")
                result = self.missions.tick()
                self._save_state()
                return {"did": "mission", **result}

            # 2. Links you saved: you already decided these matter.
            if pending_urls():
                self._note("links")
                result = self.links.run()
                self._save_state()
                return {"did": "links", **result}

            # 3. A watched topic that is due a check. These are standing
            #    instructions, so they outrank the general news sweep.
            from agent import interests as interest_store
            from agent.interests import InterestWatcher
            if interest_store.due_interest():
                self._note("interest")
                result = InterestWatcher(self.researcher, llm=self.llm).check()
                if not result.get("skipped"):
                    self._save_state()
                    return {"did": "interest", **result}

            # 4. The scheduled digest, if its time has come.
            from agent import digest
            if digest.is_due():
                self._note("digest")
                self._save_state()
                return {"did": "digest", **digest.build()}

            # 5. Keep the world briefing current. `scan()` picks the beat
            #    that has gone longest without one, and reports "skipped"
            #    when none is due yet.
            if cfg.get("learning.monitor_enabled", True):
                result = self.monitor.scan()
                if not result.get("skipped"):
                    self._note("briefing")
                    self._save_state()
                    return {"did": "briefing", **result}

            # 6. Nothing assigned — study a gap of our own.
            topics = self.pick_topics(1)
            if not topics:
                return {"skipped": "nothing to do"}
            topic = topics[0]
            self._note("curiosity")
            findings = self.researcher.study(
                topic=topic,
                max_pages=int(cfg.get("learning.pages_per_topic", 3)),
                origin="curiosity")
            # Check new material against what is already known rather than
            # filing it in isolation.
            conflicts = []
            try:
                from agent.interests import find_contradictions
                for finding in findings:
                    conflicts.extend(find_contradictions(
                        finding.get("summary", ""), topic, llm=self.llm))
            except Exception as exc:
                logger.warning("Contradiction check failed: %s", exc)
            if conflicts:
                from core import notifications
                notifications.push(
                    kind="interest",
                    title=f"Conflicting information about {topic}",
                    summary=f"{len(conflicts)} finding(s) disagree with what "
                            f"you already had",
                    body="\n\n".join(
                        f"**{c['topic']}** — {c['why']}\n\nPreviously: {c['prior']}"
                        for c in conflicts),
                    ref=f"conflict-{topic}"[:60])
            self.state.setdefault("studied", []).append(topic)
            self._save_state()
            return {"did": "curiosity", "topic": topic,
                    "findings": len(findings)}

        except Exception as exc:
            logger.exception("Background work failed")
            return {"error": f"{type(exc).__name__}: {exc}"}

    # ---- what the UI shows -------------------------------------------- #

    def recent_insights(self, limit=20) -> list:
        return [
            {"topic": e.get("topic"), "insight": e.get("content"),
             "sources": e.get("sources", []), "ts": e.get("ts"),
             "origin": e.get("origin")}
            for e in learned_store.recent(limit=limit)
        ]
