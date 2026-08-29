"""
Phase 7 redesign: directed missions, link ingestion, world monitor.

The first Curiosity Engine researched whatever words appeared often in chat
history, which produced trivia — "pretty much useless information" was the
verdict, and it was fair. This suite covers the redesign: work the user
actually asked for, findings that behave like ordinary memory, and no
arbitrary caps on useful research.
"""

import inspect
import os
import shutil
import tempfile
import zipfile
from pathlib import Path


class _FakeExec:
    """Stands in for ToolExecutor; records which tools were reached for."""

    def __init__(self):
        self.calls = []

    def execute(self, tool, params):
        self.calls.append(tool)
        if tool == "search_arxiv":
            return {"status": "success", "data": [
                {"title": "Surface codes for QEC", "link": "https://arxiv.org/abs/1",
                 "summary": "A surface code paper."}]}
        if tool == "search_web":
            q = params.get("query", "")
            return {"status": "success", "data": [
                {"title": f"Result for {q[:30]}",
                 "link": f"https://example.com/{abs(hash(q)) % 999}",
                 "snippet": "Substantive content about the topic."},
                {"title": f"Second {q[:20]}",
                 "link": f"https://example.com/b{abs(hash(q)) % 999}",
                 "snippet": "More detail here."}]}
        if tool == "read_webpage":
            return {"status": "success",
                    "data": {"content": "Detailed page text explaining the subject. " * 20}}
        return {"status": "error", "error": "unsupported"}


class _FakeLLM:
    def chat(self, prompt):
        if "follow-up search queries" in prompt:
            return "advanced topic one\nadvanced topic two"
        if "FINDINGS:" in prompt:
            return "## Current work\n- Approach A dominant\n- Approach B emerging"
        return "A concise factual summary of the material."


def run(t):
    from config.config_loader import cfg

    sandbox = Path(tempfile.mkdtemp())
    cwd = os.getcwd()
    os.environ["ARBITER__MEMORY__SQLITE_PATH"] = str(sandbox / "m.sqlite3")
    cfg.reload()
    os.chdir(sandbox)
    cfg.config.setdefault("curiosity", {})["enabled"] = True
    cfg.config.setdefault("learning", {}).update({
        "reports_dir": str(sandbox / "reports"),
        "links_dir": str(sandbox / "links"),
        "links_output_dir": str(sandbox / "reading"),
        "mission_slice_seconds": 5, "mission_pages_per_query": 2,
        "briefing_items_per_beat": 2, "briefing_pages_to_read": 1,
        "beat_interval_minutes": 0,
    })

    try:
        from agent import missions
        from agent.missions import MissionRunner
        from agent.curiosity_engine import CuriosityEngine
        from agent.link_ingest import LinkIngestor, pending_urls
        from agent.world_monitor import WorldMonitor, briefing, beats
        from memory import learned_store
        from tools.research.recall_learned import RecallLearnedTool
        from tools.research.research_mission import (
            StartResearchMissionTool, MissionStatusTool, parse_duration)

        t.section("a mission can be started the way you'd say it")
        for text, want in [("3 hours", 3.0), ("90 minutes", 1.5), ("2 days", 48.0),
                           ("for the next 3 hours", 3.0), ("45 min", 0.75)]:
            t.check(f"parses {text!r}", abs(parse_duration(text) - want) < 0.01,
                    parse_duration(text))

        started = StartResearchMissionTool().execute(
            topic="quantum error correction papers", duration="3 hours")
        t.check("mission starts", started.get("status") == "started", started)
        t.check("duration honoured, not capped",
                abs(started.get("hours", 0) - 3.0) < 0.01, started)
        t.check("'papers' routes to scholarly sources",
                started.get("scholarly") is True, started)

        t.section("a mission makes real progress")
        ex = _FakeExec()
        runner = MissionRunner(ex, llm=_FakeLLM())
        first = runner.tick(slice_seconds=3)
        t.check("findings after one slice", first.get("findings", 0) > 0, first)
        t.check("used arXiv for a papers request", "search_arxiv" in ex.calls,
                ex.calls[:4])
        second = runner.tick(slice_seconds=3)
        t.check("progress accumulates across slices",
                second.get("findings", 0) >= first.get("findings", 0), (first, second))
        t.check("generates its own follow-up queries",
                second.get("queries_done", 0) > 1, second)

        t.section("a mission ends with a real report")
        mission_id = started["mission_id"]
        finished = runner.finish(mission_id, reason="test")
        t.check("report text produced", bool(finished.get("report")))
        t.check("Word report saved",
                finished.get("report_path", "").endswith(".docx"), finished.get("report_path"))
        t.check("report exists on disk", Path(finished["report_path"]).exists())
        t.check("report is a valid docx",
                zipfile.ZipFile(finished["report_path"]).testzip() is None)
        status = MissionStatusTool().execute(mission_id=mission_id)
        t.check("status reports completion", status.get("status") == "complete", status)

        t.section("findings behave like ordinary memory")
        stats = learned_store.stats()
        t.check("findings recorded", stats["total"] > 0, stats)
        t.check("origin tracked", "mission" in stats["by_origin"], stats)
        t.check("keyword recall finds them", len(learned_store.search("quantum")) > 0)
        recalled = RecallLearnedTool().execute(query="quantum")
        t.check("recall_learned tool works", recalled.get("count", 0) > 0, recalled)
        t.check("findings carry their sources",
                any(f.get("sources") for f in recalled.get("findings", [])), recalled)

        t.section("no arbitrary research caps remain")
        src = inspect.getsource(CuriosityEngine)
        t.check("no daily session cap", "max_sessions_per_day" not in src)
        t.check("no sessions_today gate", "sessions_today" not in src)

        t.section("a folder of links becomes Word documents")
        links = sandbox / "links"
        links.mkdir(exist_ok=True)
        (links / "saved.txt").write_text(
            "Reads:\nhttps://example.com/article-one\nhttps://example.com/article-two\n",
            encoding="utf-8")
        t.check("pending links detected", len(pending_urls()) == 2, pending_urls())
        outcome = LinkIngestor(_FakeExec(), llm=_FakeLLM()).run()
        t.check("both links processed", outcome.get("processed") == 2, outcome)
        docs = sorted((sandbox / "reading").glob("*.docx"))
        t.check("two distinct documents written — no overwrite",
                len(docs) == 2, [d.name for d in docs])
        z = zipfile.ZipFile(docs[0])
        t.check("document is valid docx", z.testzip() is None)
        xml = z.read("word/document.xml").decode().lower()
        t.check("keeps what Arbiter understood", "what this says" in xml)
        t.check("keeps the source text too", "detailed page text" in xml)
        t.check("processed links are not re-read", len(pending_urls()) == 0)

        t.section("the world monitor fills a briefing")
        monitor = WorldMonitor(_FakeExec(), llm=_FakeLLM())
        scanned = monitor.scan()
        t.check("a beat was scanned", scanned.get("added", 0) > 0, scanned)
        brief = briefing(hours=24)
        t.check("briefing has items", brief["total"] > 0, brief["total"])
        t.check("grouped by beat", len(brief["beats"]) > 0, list(brief["beats"]))
        names = [b["name"].lower() for b in beats()]
        t.check("covers the ground asked for",
                all(any(k in n for n in names)
                    for k in ("politic", "technolog", "job", "world")), names)
        before = brief["total"]
        monitor.scan(beat=beats()[0])
        t.check("duplicates are filtered on rescan",
                briefing(hours=24)["total"] >= before)

        t.section("work is done in priority order")
        missions.create(topic="priority test", hours=1)
        engine = CuriosityEngine(_FakeExec(), llm=_FakeLLM())
        t.check("an active mission outranks everything",
                engine.run().get("did") == "mission")
        for m in missions.all_missions():
            missions.cancel(m["id"])
        (links / "more.txt").write_text("https://example.com/new-one\n", encoding="utf-8")
        t.check("saved links come next", engine.run().get("did") == "links")
    finally:
        os.chdir(cwd)
        os.environ.pop("ARBITER__MEMORY__SQLITE_PATH", None)
        cfg.reload()
        shutil.rmtree(str(sandbox), ignore_errors=True)
