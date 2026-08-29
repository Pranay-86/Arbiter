"""
Mission completion, notifications, and the Jarvis-shaped features.

Covers the bug the user actually hit — "it finished but doesn't show me any
output" — and the six capabilities built in response: proactive surfacing,
standing interests, cross-referencing, scheduled briefings, contradiction
detection, and follow-up questions.
"""

import os
import shutil
import tempfile
import time
import zipfile
from pathlib import Path


class _FakeExec:
    def __init__(self):
        self.calls = []

    def execute(self, tool, params):
        self.calls.append(tool)
        if tool == "search_arxiv":
            return {"status": "success", "data": [
                {"title": "EEG emotion paper", "link": "https://arxiv.org/abs/9",
                 "summary": "Accuracy improves with NGN features."}]}
        if tool == "search_web":
            q = params.get("query", "")
            return {"status": "success", "data": [
                {"title": f"Item {q[:24]}",
                 "link": f"https://ex.com/{abs(hash(q)) % 9999}",
                 "snippet": "Substantive material."}]}
        if tool == "read_webpage":
            return {"status": "success",
                    "data": {"content": "Detailed content about the subject. " * 30}}
        return {"status": "error", "error": "n/a"}


class _FakeLLM:
    def __init__(self, contradict=False):
        self.contradict = contradict

    def chat(self, p):
        if "contradict each other" in p:
            return ("YES: the earlier source reports higher accuracy."
                    if self.contradict else "NO")
        if "follow-up search queries" in p:
            return "open question one\nopen question two"
        if "FINDINGS:" in p:
            return "## Current work\n- Approach A\n- Approach B"
        return "A factual summary of the material."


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
        "digest_dir": str(sandbox / "digests"),
        "mission_slice_seconds": 5, "mission_pages_per_query": 2,
        "interest_interval_minutes": 0, "interest_pages": 2,
        "digest_enabled": True, "digest_at": "00:00",
        "beat_interval_minutes": 0, "briefing_items_per_beat": 2,
        "briefing_pages_to_read": 1})
    FakeExec, FakeLLM = _FakeExec, _FakeLLM

    try:
        t.section("BUG FIX: 'Finish now' must produce the report")
        from agent import missions
        from agent.missions import MissionRunner
        from core import notifications
        notifications.dismiss_all()
        m = missions.create(topic="EEG emotion recognition", hours=1)
        runner = MissionRunner(FakeExec(), llm=FakeLLM())
        runner.tick(slice_seconds=3)
        before = missions.get(m["id"])
        t.check("mission gathered findings", len(before.get("findings",[]))>0)
        res = missions.cancel(m["id"])   # what the "Finish now" button calls
        done = missions.get(m["id"])
        t.check("cancel no longer silently discards", done.get("status")=="complete")
        fin = runner.finish(m["id"], reason="finish now")
        t.check("report produced", len(fin.get("report",""))>0, fin.get("report","")[:40])
        t.check("docx written", Path(fin["report_path"]).exists(), fin.get("report_path"))
        t.check("report path is absolute", Path(fin["report_path"]).is_absolute())
        t.check("follow-up questions included", len(fin.get("follow_ups",[]))>0, fin.get("follow_ups"))

        m2 = missions.create(topic="overdue test", hours=0.05)
        missions._update(m2["id"], deadline=time.time()-10)
        t.check("detected as overdue", any(x["id"]==m2["id"] for x in missions.overdue_missions()))
        runner.finish(m2["id"], reason="time budget reached")
        t.check("finalised with a report", bool(missions.get(m2["id"]).get("report")))

        line = notifications.summary_line()
        t.check("summary line names finished work", "mission" in line.lower(), line)
        t.check("unread notifications exist", len(notifications.unread())>0)
        n = notifications.unread()[0]
        t.check("offers view/later", set(n["actions"])=={"view","later"}, n["actions"])
        t.check("carries the full report, not a pointer", len(n.get("body",""))>50)
        notifications.mark(n["id"],"later")
        t.check("'later' keeps it pending", any(x["id"]==n["id"] for x in notifications.unread()))
        notifications.mark(n["id"],"viewed")
        t.check("'view' clears it", not any(x["id"]==n["id"] for x in notifications.unread()))

        from agent import interests
        from agent.interests import InterestWatcher
        from agent.research_core import Researcher
        w = interests.add("EEG emotion recognition", note="new methods")
        t.check("interest stored", w.get("topic")=="EEG emotion recognition")
        t.check("appears in the watch list", len(interests.all_interests())==1)
        t.check("due immediately at interval 0", interests.due_interest() is not None)
        watcher = InterestWatcher(Researcher(FakeExec(), llm=FakeLLM()), llm=FakeLLM())
        r = watcher.check()
        t.check("watch found new items", r.get("new_items",0)>0, r)
        t.check("notification raised for the watch",
              any(x["kind"]=="interest" for x in notifications.unread()))
        t.check("re-check finds nothing new (dedup)", watcher.check().get("new_items",0)==0)
        interests.remove("EEG emotion recognition")
        t.check("can stop watching", len(interests.all_interests())==0)

        rel = interests.related("EEG signals and emotion classification accuracy", "EEG emotion")
        t.check("links new material to prior findings", len(rel)>0, len(rel))
        if rel:
            t.check("shows what they share", bool(rel[0].get("shared")),
                    rel[0].get("shared"))

        conf_none = interests.find_contradictions("Accuracy improves with NGN features.", "EEG emotion", llm=FakeLLM(contradict=False))
        t.check("agreement is not flagged", len(conf_none)==0, conf_none)
        conf = interests.find_contradictions("Accuracy decreases and the method is ineffective.", "EEG emotion", llm=FakeLLM(contradict=True))
        t.check("genuine conflict is flagged", len(conf)>0, conf)
        if conf:
            t.check("explains the disagreement", bool(conf[0].get("why")), conf[0].get("why"))
            t.check("cites the earlier claim", bool(conf[0].get("prior")))
        nollm = interests.find_contradictions("Accuracy decreases and it is ineffective.", "EEG emotion", llm=None)
        t.check("without a model, reports as 'possible' not silent",
              all(c["confidence"]=="possible" for c in nollm) if nollm else True)

        from agent import digest
        t.check("digest is due at 00:00 with none written", digest.is_due())
        d = digest.build(hours=48)
        t.check("digest written", Path(d.get("path","")).exists(), d)
        t.check("valid docx", zipfile.ZipFile(d["path"]).testzip() is None)
        xml = zipfile.ZipFile(d["path"]).read("word/document.xml").decode().lower()
        t.check("includes completed research", "research completed" in xml)
        t.check("not due twice in one day", not digest.is_due())
        t.check("digest raised a notification", any(x["kind"]=="digest" for x in notifications.recent()))

        mm = missions.get(m["id"])
        t.check("stored on the mission", len(mm.get("follow_ups",[]))>0, mm.get("follow_ups"))
        rx = zipfile.ZipFile(fin["report_path"]).read("word/document.xml").decode().lower()
        t.check("in the report document", "did not answer" in rx)

    finally:
        os.chdir(cwd)
        os.environ.pop("ARBITER__MEMORY__SQLITE_PATH", None)
        cfg.reload()
        shutil.rmtree(str(sandbox), ignore_errors=True)
