"""
Planner fallback routing, task-graph reconciliation, action validation.

Regression cover for bugs #10, #14, #15, #16, #17, #18, #19 and the
2026-08-03 additions (premature final_answer, local-path fallback).
"""

from pathlib import Path
import tempfile


class _State:
    def __init__(self, req, graph=None, obs=None, hist=None):
        self.user_request = req
        self.task_graph = graph
        self.observations = obs or []
        self.tool_history = hist or []
        self.goal = ""


class _Reasoning:
    def __init__(self, ci="do the thing", entities=None):
        self.corrected_input = ci
        self.true_intent = ci
        self.entities = entities or {}


class _Registry:
    def get_tool(self, name):
        return object()


def run(t):
    from core.task_graph import TaskGraph
    from core.action_validator import ActionValidator
    from planner.planner_agent import PlannerAgent
    from agent.agent_loop import AgentLoop

    t.section("task graph: unrelated tools cannot close planned steps (bug #15)")
    g = TaskGraph.from_tool_sequence(["write_file", "run_command"])
    g.mark_next_matching("write_file", "complete")
    t.check("bogus tool consumes nothing",
            g.mark_next_matching("search_arxiv", "complete") is None)
    t.check("planned step still pending", g.next_ready_task().description == "run_command")
    t.check("graph not falsely complete", not g.is_complete())
    g.mark_next_matching("run_command", "complete")
    t.check("real tool completes it", g.is_complete())

    t.section("task graph: equivalence groups allow honest substitutions")
    g = TaskGraph.from_tool_sequence(["write_file", "run_python"])
    g.mark_next_matching("write_file", "complete")
    t.check("run_command satisfies run_python",
            g.mark_next_matching("run_command", "complete") is not None and g.is_complete())
    t.check("open_application satisfies open_file",
            TaskGraph.from_tool_sequence(["open_file"])
            .mark_next_matching("open_application", "complete") is not None)
    t.check("search_arxiv satisfies search_web",
            TaskGraph.from_tool_sequence(["search_web"])
            .mark_next_matching("search_arxiv", "complete") is not None)
    t.check("notify does NOT satisfy write_file",
            TaskGraph.from_tool_sequence(["write_file"])
            .mark_next_matching("notify", "complete") is None)

    t.section("final_answer survives validation (bug #17)")
    class Reg2:
        def get_tool(self, n):
            if n == "run_command":
                return type("T", (), {"parameters": {"command": "string -- cmd"}})()
            return None
    v = ActionValidator(Reg2())
    ok, corr, err = v.validate({"action": "final_answer",
                                "parameters": {"answer": "Python 3.14.6"}})
    t.check("accepted", ok and corr["parameters"]["answer"] == "Python 3.14.6", err)
    ok, corr, err = v.validate({"action": "final_answer"})
    t.check("accepted without params", ok and corr["parameters"] == {}, err)
    ok, _, err = v.validate({"action": "not_a_real_tool", "parameters": {}})
    t.check("unknown tool still rejected", not ok and "Unknown tool" in (err or ""), err)
    ok, corr, _ = v.validate({"action": "run_command", "parameters": {"command": "echo hi"}})
    t.check("normal tool validates", ok and corr["parameters"]["command"] == "echo hi")

    t.section("planner fallback does not hijack tasks (bug #14)")
    P = PlannerAgent.__new__(PlannerAgent)
    P.registry = _Registry()

    tmp = Path(tempfile.mkdtemp())
    script = tmp / "fibonacci.py"
    script.write_text("a,b=0,1\nfor _ in range(20):\n    print(a); a,b=b,a+b\n", encoding="utf-8")
    obs = [{"tool": "write_file", "status": "success",
            "data": {"status": "written", "path": str(script)}}]

    g = TaskGraph.from_tool_sequence(["write_file", "run_command"])
    g.mark_next_matching("write_file", "complete")
    st = _State("write a fibonacci script and run it", g, obs, ["write_file"])
    out = P._smart_fallback(st, set(), _Reasoning())
    t.check("resumes the planned step", out[0]["action"] == "run_command", out)
    t.check("with a runnable command (bug #18)",
            "fibonacci.py" in out[0]["parameters"]["command"], out)

    out = P._smart_fallback(_State("find the attention is all you need paper on arxiv"),
                            set(), _Reasoning("find the attention paper on arxiv"))
    t.check("genuine research still uses arxiv", out[0]["action"] == "search_arxiv", out)
    out = P._smart_fallback(_State("what is the weather in tokyo"), set(),
                            _Reasoning("what is the weather in tokyo"))
    t.check("non-research uses web search", out[0]["action"] == "search_web", out)
    out = P._smart_fallback(
        _State("read C:\\missing.txt",
               obs=[{"tool": "read_file", "status": "error", "error": "File not found"}],
               hist=["read_file"]),
        {"read_file"}, _Reasoning())
    t.check("observed failure finishes instead of flailing",
            out[0]["action"] == "final_answer", out)

    t.section("local paths beat blind web search (2026-08-03)")
    out = P._smart_fallback(
        _State(r"read the file C:\does_not_exist_12345.txt and tell me what's in it"),
        set(), _Reasoning())
    t.check("file request -> read_file", out[0]["action"] == "read_file", out)
    t.check("correct path extracted",
            out[0]["parameters"]["path"] == r"C:\does_not_exist_12345.txt", out)
    t.check("POSIX path detected",
            PlannerAgent._extract_local_path("open /home/me/notes.txt") == "/home/me/notes.txt")
    t.check("no false positive on prose",
            PlannerAgent._extract_local_path("what is the current version of python") == "")

    t.section("_guess_params reconstructs from history (bug #18)")
    st = _State("fib", obs=obs, hist=["write_file"])
    t.check("run_command gets python <path>",
            "fibonacci.py" in PlannerAgent._guess_params("run_command", st, _Reasoning())["command"])
    t.check("run_python reads the source back",
            "range(20)" in PlannerAgent._guess_params("run_python", st, _Reasoning())["code"])
    t.check("open_file inherits the written path",
            PlannerAgent._guess_params("open_file", st, _Reasoning())["path"] == str(script))
    t.check("search gets a query",
            PlannerAgent._guess_params("search_web", _State("q"), _Reasoning()).get("query"))

    t.section("sanitiser drops empty required arguments (bug #19)")
    L = AgentLoop.__new__(AgentLoop)
    class S2:
        tool_history = []
    t.check("empty run_command dropped",
            L._sanitise_candidates([{"action": "run_command", "parameters": {"command": ""}}], S2()) == [])
    t.check("blank run_python dropped",
            L._sanitise_candidates([{"action": "run_python", "parameters": {"code": "  "}}], S2()) == [])
    t.check("write_file without path dropped",
            L._sanitise_candidates([{"action": "write_file",
                                     "parameters": {"path": "", "content": "x"}}], S2()) == [])
    t.check("valid action kept",
            len(L._sanitise_candidates([{"action": "run_command",
                                         "parameters": {"command": "echo hi"}}], S2())) == 1)
    t.check("final_answer never dropped",
            len(L._sanitise_candidates([{"action": "final_answer",
                                         "parameters": {"answer": "x"}}], S2())) == 1)

    t.section("source guards present")
    src = Path("agent/agent_loop.py").read_text(encoding="utf-8")
    t.check("premature final_answer rejected (2026-08-03)",
            "premature_answers" in src and "premature_answers < 2" in src)
    t.check("real tool errors surfaced (bug #10)",
            "reporting last tool error instead" in src)
    t.check("empty final_answer synthesizes (bug #16)",
            "_synthesize_final_answer(user_input, state)" in src)
    rg = Path("models/response_generator.py").read_text(encoding="utf-8")
    t.check("synthesis must include tool output (2026-08-03)",
            "INCLUDE THAT" in rg and "console window" in rg)

    t.section("follow-up detection suppresses semantic memory (2026-08-03)")
    from agent.agent_loop import _is_followup
    followups = ["can you write it in python instead and run it",
                 "rewrite that as a class", "do it again", "open the same file",
                 "can you open it", "now run it", "make it bigger",
                 "do that again please", "try another one"]
    for phrase in followups:
        t.check(f"follow-up: {phrase[:34]!r}", _is_followup(phrase), phrase)

    standalone = [
        "search the web for the current version of python",
        "write a python script that prints fibonacci numbers to my desktop",
        "write a python script that prints the first 20 fibonacci numbers to my desktop and run it",
        "open notepad for me", "what is 847 times 236",
        "write a shopping list with 5 items to my desktop and show it to me",
        "write a python class for a linked list to my desktop",
        # self-contained despite trailing pronouns
        r"read the file C:\does_not_exist_12345.txt and tell me what is in it",
        "summarize https://example.com/article and tell me about it",
    ]
    for phrase in standalone:
        t.check(f"standalone: {phrase[:34]!r}", not _is_followup(phrase), phrase)

    src = Path("agent/agent_loop.py").read_text(encoding="utf-8")
    t.check("memory suppressed when a follow-up is detected",
            "semantic memory suppressed for reasoning" in src)
    t.check("explicit pronoun-resolution instruction added",
            "Resolve every" in src and "pronoun against it" in src)

    t.section("optional numeric params never crash the loop (bug #33)")
    from agent.agent_loop import _safe_float
    # ActionValidator fills omitted params with "", so the common path of a
    # tool declaring an optional numeric argument that the model does not
    # supply produced float("") -> uncaught ValueError -> whole task dead.
    for value, expected in [("", 0.0), (None, 0.0), ("  ", 0.0), ("abc", 0.0),
                            ([], 0.0), ({}, 0.0), ("2.5", 2.5), (3, 3.0),
                            (0, 0.0), ("-1.5", -1.5)]:
        t.check(f"_safe_float({value!r}) -> {expected}",
                _safe_float(value) == expected, _safe_float(value))
    t.check("custom default honoured", _safe_float("", 9.0) == 9.0)

    # And the validator really does produce the empty string that caused it.
    class _TypeText:
        parameters = {"text": "string — text", "delay": "float — seconds",
                      "hotkey": "string — keys"}

    class _R:
        def get_tool(self, n): return _TypeText()

    okv, corrected, _ = ActionValidator(_R()).validate(
        {"action": "type_text", "parameters": {"text": "hi"}})
    t.check("validator fills the omitted param with ''",
            corrected["parameters"].get("delay") == "", corrected)
    t.check("and _safe_float survives exactly that value",
            _safe_float(corrected["parameters"]["delay"]) == 0.0)
    src = Path("agent/agent_loop.py").read_text(encoding="utf-8")
    t.check("loop no longer calls bare float() on a parameter",
            'float(params.get("delay", 0))' not in src)

    t.section("all-failed tasks report the real error (2026-08-03)")
    class _Responder:
        def generate(self, q, tr):
            raise AssertionError("must not synthesize when nothing succeeded")

    L2 = AgentLoop.__new__(AgentLoop)
    L2.responder = _Responder()

    class _Failed:
        observations = [{"tool": "read_file", "status": "error", "data": None,
                         "error": "File not found: 'C:\\does_not_exist_12345.txt'"}]

    ans = L2._synthesize_final_answer("read a missing file", _Failed())
    t.check("names the actual error", "does_not_exist_12345" in ans, ans)
    t.check("not the blanket message", "wasn't able to complete" not in ans, ans)

    class _Nothing:
        observations = []

    t.check("no observations at all -> generic message is still fine",
            "wasn't able to complete" in L2._synthesize_final_answer("q", _Nothing()))
