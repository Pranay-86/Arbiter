"""
LLM router behaviour and the agent loop's failure guards.

Regression cover for bugs #6, #8, #9 (PROJECT_REPORT.md Part VI): hardcoded
timeout, reasoning effort never sent, and LLM error strings being handed to
the user as answers.
"""

import importlib
import sys
import types


def _fake_requests(state):
    mod = types.ModuleType("requests")

    class RequestException(Exception):
        pass

    class Resp:
        def __init__(self, data):
            self._d = data

        def raise_for_status(self):
            pass

        def json(self):
            return self._d

    def post(url, json=None, timeout=None):
        state["calls"].append({"payload": json, "timeout": timeout})
        return Resp(state["responses"].pop(0))

    mod.RequestException = RequestException
    mod.post = post
    return mod


def run(t):
    import importlib
    state = {"calls": [], "responses": []}
    sys.modules["requests"] = _fake_requests(state)
    import models.llm_router as LR
    importlib.reload(LR)

    t.section("reasoning effort + timeout are sent (bugs #6, #8)")
    state["calls"].clear()
    state["responses"] = [{"response": "hello"}]
    r = LR.LLMRouter()
    out = r.chat("hi")
    payload = state["calls"][0]["payload"]
    t.check("think parameter sent", payload.get("think") == "low", payload)
    t.check("timeout from config, not hardcoded 60",
            state["calls"][0]["timeout"] != 60, state["calls"][0]["timeout"])
    t.check("num_predict from config", payload["options"]["num_predict"] >= 4096, payload)
    t.check("normal answer returned", out == "hello")

    t.section("reasoning overflow retries once")
    state["calls"].clear()
    state["responses"] = [{"response": "", "thinking": "long analysis..."},
                          {"response": "final answer here"}]
    budget = r.max_tokens
    out = r.chat("hi")
    t.check("retried", len(state["calls"]) == 2, len(state["calls"]))
    t.check("retry doubled the budget",
            state["calls"][1]["payload"]["options"]["num_predict"] == budget * 2)
    t.check("answer recovered", out == "final answer here", out)
    t.check("budget restored afterwards", r.max_tokens == budget)

    state["calls"].clear()
    state["responses"] = [{"response": "", "thinking": "x"}, {"response": "", "thinking": "y"}]
    out = r.chat("hi")
    t.check("double overflow degrades gracefully",
            out.lower().startswith("llm request failed"), out[:60])

    state["calls"].clear()
    state["responses"] = [{"response": "ok"}]
    saved, r.reasoning_effort = r.reasoning_effort, ""
    r.chat("hi")
    t.check("empty effort omits think field", "think" not in state["calls"][0]["payload"])
    r.reasoning_effort = saved

    t.section("non-thinking models still work (2026-08-03 regression)")
    # A model without a thinking mode makes Ollama reject the whole request.
    # Sending `think` unconditionally took Arbiter from working to failing
    # EVERY call -- the qwen2.5:7b comparison run scored 10/24 with the LLM
    # unreachable on all 42 turns.
    class _Rejecting:
        """Server that 400s any request carrying `think`."""
        def __init__(self, state): self.state = state

        def post(self, url, json=None, timeout=None):
            self.state["calls"].append(json)
            if "think" in json:
                return _Resp({}, 400, '{"error":"model does not support thinking"}')
            return _Resp({"response": "answer from a non-thinking model"})

    class _Resp:
        def __init__(self, data, code=200, text=""):
            self._d, self.status_code, self.text = data, code, text

        def raise_for_status(self):
            if self.status_code >= 400:
                exc = sys.modules["requests"].RequestException(f"{self.status_code} Error")
                exc.response = self
                raise exc

        def json(self): return self._d

    st = {"calls": []}
    server = _Rejecting(st)
    saved_post = sys.modules["requests"].post
    sys.modules["requests"].post = server.post
    importlib.reload(LR)
    r2 = LR.LLMRouter()
    answer = r2.chat("hello")
    t.check("first attempt carries think", "think" in st["calls"][0])
    t.check("retried without think", "think" not in st["calls"][1], st["calls"])
    t.check("answer recovered", answer == "answer from a non-thinking model", answer)
    t.check("capability remembered", r2._think_supported is False)
    st["calls"].clear()
    r2.chat("again")
    t.check("later calls omit think entirely", "think" not in st["calls"][0])
    t.check("only one call needed now", len(st["calls"]) == 1)
    sys.modules["requests"].post = saved_post
    importlib.reload(LR)

    t.section("LLM errors never become answers (bug #9)")
    from agent.agent_loop import AgentLoop
    L = AgentLoop.__new__(AgentLoop)
    t.check("detects request failure", L._is_llm_failure("LLM request failed: 500 Server Error"))
    t.check("detects overflow message",
            L._is_llm_failure("Model spent its whole token budget reasoning"))
    t.check("normal answer is not a failure",
            not L._is_llm_failure("Python 3.14.6 is the latest version."))

    class FakeState:
        observations = [
            {"tool": "search_web", "status": "success",
             "data": [{"title": "T", "link": "http://x"}]},
            {"tool": "read_webpage", "status": "success",
             "data": {"content": "Python 3.14.6 is latest"}},
        ]

    L.responder = type("R", (), {"generate": lambda s, q, tr: "LLM request failed: 500"})()
    ans = L._synthesize_final_answer("q", FakeState())
    t.check("failed synthesis falls back to raw output",
            "3.14.6" in ans and "LLM request failed" not in ans, ans[:80])
    L.responder = type("R", (), {"generate": lambda s, q, tr: "Python 3.14.6 is current."})()
    t.check("good synthesis used",
            L._synthesize_final_answer("q", FakeState()) == "Python 3.14.6 is current.")

    def _boom(self, q, tr):
        raise RuntimeError("boom")
    L.responder = type("R", (), {"generate": _boom})()
    t.check("exception falls back to raw output",
            "3.14.6" in L._synthesize_final_answer("q", FakeState()))

    t.section("identity enforcement targets claims, not vocabulary (P2.3)")
    ident = LR.LLMRouter.__new__(LR.LLMRouter)
    ident.identity = "Arbiter"
    ident.forbidden = ["llama", "openai", "chatgpt", "qwen", "i was created by"]

    claims = {
        "I am ChatGPT, how can I help?": "Arbiter",
        "I'm Qwen and I can assist.": "Arbiter",
        "My name is Llama.": "Arbiter",
        "You are talking to ChatGPT now.": "Arbiter",
        "I was created by OpenAI.": "Arbiter",
    }
    for text, expected in claims.items():
        out = ident._enforce_identity(text)
        t.check(f"claim rewritten: {text[:30]!r}", expected in out, out)

    # The bug: legitimate prose and code must survive untouched.
    intact = [
        "The OpenAI API charges per token.",
        "import openai\nclient = openai.Client()",
        "Compare Llama 3 with Qwen 2.5 for local inference.",
        "ChatGPT is a product; this is a technical comparison.",
        "Ollama can run llama3, qwen2.5 and gpt-oss models.",
    ]
    for text in intact:
        t.check(f"prose intact: {text[:34]!r}", ident._enforce_identity(text) == text,
                ident._enforce_identity(text))
    t.check("empty input safe", ident._enforce_identity("") == "")

    t.section("chat path guards against a dead model")
    class FakeMem:
        def add(self, *a):
            raise AssertionError("a failed turn must not be persisted")

        def retrieve(self, *a, **k):
            return []

    L.llm = type("L", (), {"chat": lambda s, p: "LLM request failed: connection refused"})()
    L.memory = FakeMem()
    L._last_task_result = None
    L._last_task_input = None
    L.on_event = None
    out = L.handle_chat("hello there")
    t.check("friendly message, not the raw error",
            "couldn't reach the language model" in out, out[:70])
    t.check("failure recorded in trace",
            (L.last_trace or {}).get("error", "").startswith("LLM request failed"))
