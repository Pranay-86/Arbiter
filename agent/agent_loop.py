import json
import os
import re
import time
import uuid
from config.config_loader import cfg
from core.task_state import TaskState
from core.task_graph import TaskGraph
from core.logger import get_logger
from tools.executor import ToolExecutor
from agent.intent_router import IntentRouter
from core.action_validator import ActionValidator
from agent.reflection_engine import ReflectionEngine, _SEARCH_TOOLS
from planner.planner_agent import PlannerAgent
from planner.critic_agent import CriticAgent
from planner.reasoner import Reasoner
from memory.vector_store import VectorStore
from memory.knowledge_engine import KnowledgeEngine
from memory.conversation_memory import ConversationMemory
from models.response_generator import ResponseGenerator
from agent.prompts import SYSTEM_PROMPT_CHAT

logger = get_logger("agent_loop")

_WINVAR_RE = re.compile(r"%([A-Za-z_][A-Za-z0-9_]*)%")


def _expand_env(value: str) -> str:
    """
    Expand %WINDOWS_STYLE% and $POSIX_STYLE environment variables.

    os.path.expandvars only understands %VAR% on Windows, so relying on it
    made this behaviour platform-dependent (and untestable off-Windows).
    Unknown variables are left as-is rather than blanked, so a stray "100%"
    in a filename survives untouched.
    """
    def _sub(match):
        return os.environ.get(match.group(1), match.group(0))
    value = _WINVAR_RE.sub(_sub, value)
    if "$" in value:
        value = os.path.expandvars(value)
    return value


# Detecting a message that leans on the previous turn.
#
# Two tiers, because a bare pronoun is not enough evidence on its own:
# "write a python script THAT prints fibonacci numbers" uses "that" as a
# relative pronoun, not a back-reference, and suppressing memory for it
# would be wrong. So an unambiguous word triggers on its own, while a bare
# pronoun only counts in a short message -- long self-contained requests
# carry their own subject.
_FOLLOWUP_STRONG_RE = re.compile(
    r"\b(instead|again|rewrite|redo|same|another|as well)\b", re.IGNORECASE)
_FOLLOWUP_WEAK_RE = re.compile(
    r"\b(it|that|this|those|these|them|its)\b", re.IGNORECASE)
_FOLLOWUP_MAX_WORDS = 10
# A path, URL, or quoted phrase means the message carries its own subject.
_SELF_CONTAINED_RE = re.compile(
    r"([A-Za-z]:[\\/]|\\\\\w|https?://|/\w+/|\"[^\"]{3,}\"|'[^']{3,}')")


def _safe_float(value, default=0.0) -> float:
    """
    Coerce to float without ever raising.

    ActionValidator fills any parameter the model omitted with "" rather
    than dropping it, so `float(params["delay"])` sees an empty string on
    the common path where a tool declares an optional numeric argument and
    the model simply doesn't supply one. A bare float() there took down the
    entire task with an uncaught ValueError -- found on 2026-08-03 when a
    qwen2.5:3b eval run produced
    "[EXCEPTION] ValueError: could not convert string to float: ''".
    """
    try:
        if value is None or value == "":
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _is_followup(text: str) -> bool:
    """
    True if the message needs the preceding turn to be understood.

    Used to decide whether semantic memory is shown to the Reasoner at all.
    When the user says "it", the referent is the thing just discussed -- an
    older, merely-similar conversation can only mislead. This is the
    residual half of the memory-hijack bug: labelling the two context tiers
    (Part VII) reduced it but did not stop the Reasoner reaching past the
    previous turn for an unrelated "write a hello world script".
    """
    if not text:
        return False
    if _FOLLOWUP_STRONG_RE.search(text):
        return True
    # A message that names its own subject -- a path, a URL, a quoted
    # string -- is self-contained no matter how many pronouns trail after
    # it. "read the file C:\x.txt and tell me what's in it" ends in "it"
    # but refers to nothing outside itself.
    if _SELF_CONTAINED_RE.search(text):
        return False
    return (len(text.split()) <= _FOLLOWUP_MAX_WORDS
            and bool(_FOLLOWUP_WEAK_RE.search(text)))


_DESKTOP  = os.path.join(os.path.expanduser("~"), "Desktop")
_USERNAME = os.environ.get("USERNAME") or os.environ.get("USER") or "User"
_HOME     = os.path.expanduser("~")


class AgentLoop:
    """
    Single unified execution loop for every tool-using request:

        reason once -> [propose -> validate -> critique -> execute -> reflect] loop

    This used to be two separate paths — a fast open-loop "sequence" mode
    (one LLM call, execute the whole plan blind) and an adaptive
    "research" mode (reason/plan/critic/reflect per step) — selected by a
    fragile keyword classifier. Per a deliberate choice to prioritize
    correctness and consistency over the latency win of the old fast path,
    everything now goes through the adaptive loop. The Reasoner's
    `first_action` still lets the planner skip straight to execution on
    step 1 when confidence is high, so simple tasks aren't paying for a
    full planner deliberation on every step — just the fixed cost of one
    upfront reasoning call.
    """

    def __init__(self, llm, registry):
        self.llm       = llm
        self.registry  = registry
        self.max_steps = cfg.get("agent.max_steps", 15)

        self.tool_executor = ToolExecutor(registry)
        self.vector_store  = VectorStore()
        self.knowledge     = KnowledgeEngine(llm, self.vector_store)
        self.memory        = ConversationMemory()

        self.reasoner  = Reasoner(llm, registry)
        self.planner   = PlannerAgent(llm, registry, self.knowledge)
        self.critic    = CriticAgent(llm)
        self.validator = ActionValidator(registry)
        self.router    = IntentRouter()
        self.reflector = ReflectionEngine()
        self.responder = ResponseGenerator(llm)

        self._last_task_result = None
        self._last_task_input  = None

        # Structured record of what the *last* run() call actually did —
        # tool calls, their statuses, and the task graph's final state.
        # Nothing outside AgentLoop reads this (run()/handle_task() still
        # return a plain string, so CLIInterface and anything else that
        # only expects text is unaffected), but the GUI reads it right
        # after a worker call finishes to show a real per-message tool
        # trace instead of a debug toggle that did nothing. Previously
        # this data existed only in logs/arbiter.log with no programmatic
        # consumer — flagged as a gap in ROBUSTNESS_PLAN.md's backlog.
        self.last_trace = None

        # Id of the task currently executing; journal entries are tagged with
        # it so a whole task can be reversed in one call.
        self.current_task_id = ""

        # Pending background results are mentioned once per session, not
        # on every message.
        self._announced_news = False

        # Optional live-progress hook for interfaces that want to show
        # what the agent is doing *while* it works (the web GUI streams
        # these over SSE). Set to a callable taking one dict argument.
        # Emission is best-effort: a broken callback can never take down
        # the loop itself. None (the default) costs nothing — CLI and
        # any other caller that doesn't set it are unaffected.
        self.on_event = None

        # Cooperative cancellation for interfaces with a Stop control.
        # Checked between steps (a tool already executing can't be
        # interrupted mid-call — same limitation the old GUI had).
        self.cancel_requested = False

    def _emit(self, etype: str, **data):
        if self.on_event is None:
            return
        try:
            self.on_event({"type": etype, **data})
        except Exception as exc:
            logger.warning("on_event hook failed (%s): %s", etype, exc)

    # ------------------------------------------------------------------ #
    #  Path resolution                                                     #
    # ------------------------------------------------------------------ #

    def _resolve_paths(self, actions: list) -> list:
        replacements = {
            "DESKTOP_PATH": _DESKTOP,
            "DESKTOP":      _DESKTOP,
            "~/Desktop":    _DESKTOP,
            "~/desktop":    _DESKTOP,
            "HOME":         _HOME,
            "~":            _HOME,
            "USERNAME":     _USERNAME,
        }
        resolved = []
        for action in actions:
            params = dict(action.get("parameters", {}) or {})
            for key, value in params.items():
                if isinstance(value, str):
                    for placeholder, real in replacements.items():
                        value = value.replace(placeholder, real)
                    # Models frequently emit Windows environment-variable
                    # syntax (%USERPROFILE%\Desktop, $HOME/...). Unexpanded,
                    # write_file happily creates a literal "%USERPROFILE%"
                    # folder next to the working directory -- the file looks
                    # saved, is nowhere the user can find it, and the follow-up
                    # `python %USERPROFILE%\...` fails because cmd DOES expand
                    # it. Observed in the 2026-08-01 eval on every B1 run.
                    if "%" in value or "$" in value:
                        value = _expand_env(value)
                    params[key] = value
            resolved.append({**action, "parameters": params})
        return resolved

    # ------------------------------------------------------------------ #
    #  Action sanitiser                                                    #
    # ------------------------------------------------------------------ #

    def _sanitise_candidates(self, candidates: list, state) -> list:
        """
        Hard rule: if write_file has already happened (or is among the
        current candidates), never let open_application through — opening
        a blank app after content is already saved to disk just confuses
        the user. This used to be checked against a whole pre-generated
        plan at once; now it checks the running tool_history plus whatever
        is being proposed this step, since the loop only ever looks 1-2
        actions ahead.
        """
        candidate_tools = [c.get("action", "") for c in candidates]
        has_write_file  = "write_file" in state.tool_history or "write_file" in candidate_tools
        has_open_app    = "open_application" in candidate_tools

        if has_write_file and has_open_app:
            before = list(candidate_tools)
            candidates = [c for c in candidates if c.get("action") != "open_application"]
            logger.info(
                "Sanitiser: removed open_application (write_file present). %s → %s",
                before, [c.get("action") for c in candidates]
            )

        # Drop actions whose essential argument is empty. Executing them
        # wastes a step and produces a dead-end answer like "No command
        # provided." (seen on every B1 run of the 2026-08-01 eval); dropping
        # them instead leaves the planned step pending so the planner gets
        # another attempt with the observation history in front of it.
        _REQUIRED = {"run_command": "command", "run_python": "code",
                     "write_file": "path", "read_file": "path",
                     "open_file": "path", "open_application": "app",
                     "open_url": "url", "read_webpage": "url",
                     "search_web": "query", "search_arxiv": "query"}
        kept = []
        for action in candidates:
            key = _REQUIRED.get(action.get("action", ""))
            if key and not str((action.get("parameters") or {}).get(key, "")).strip():
                logger.warning("Sanitiser: dropped %s with empty '%s'",
                               action.get("action"), key)
                continue
            kept.append(action)
        candidates = kept

        # Remove type_text steps that look like save-dialog inputs
        # (path-like strings with slashes and dots) — dialog timing is unreliable.
        sanitised = []
        for action in candidates:
            if action.get("action") == "type_text":
                text = (action.get("parameters") or {}).get("text", "")
                if text and ("/" in text or "\\" in text) and "." in text:
                    logger.warning(
                        "Sanitiser: removed type_text with path-like text: '%s'", text
                    )
                    continue
            sanitised.append(action)

        return sanitised

    # ------------------------------------------------------------------ #
    #  Output formatting                                                   #
    # ------------------------------------------------------------------ #

    def _format_output(self, data, tool: str = "") -> str:
        if data is None:
            return "Done."
        if isinstance(data, dict):
            s = data.get("status", "")
            if s == "downloaded":
                return f"✓ Downloaded: {data.get('file', data.get('path', ''))}"
            if s == "written":
                return f"✓ Saved: {data.get('path', '')}"
            if s == "appended":
                return f"✓ Appended: {data.get('path', '')}"
            if s in ("copied", "moved"):
                return f"✓ {s.capitalize()}: {data.get('destination', '')}"
            if s == "deleted":
                return f"✓ Deleted: {data.get('path', '')}"
            if s == "created":
                return f"✓ Created: {data.get('path', '')}"
            if s == "opened":
                return f"✓ Opened: {data.get('path', '')}"
            if s == "error":
                return f"✗ {data.get('message', 'Error')}"
            if s == "success" or tool in (
                "open_application", "close_application",
                "type_text", "mouse_click", "notify",
            ):
                r = data.get("result", "")
                return f"✓ {r}" if r else "✓ Done."
            if "stdout" in data:
                out = data["stdout"].strip()
                return out if out else "Executed (no output)."
            if "file" in data:
                return f"✓ File: {data['file']}"
            if "path" in data:
                return f"✓ Path: {data['path']}"
            if "content" in data:
                return data["content"]
            if "matches" in data:
                m = data["matches"]
                return "\n".join(f"• {x}" for x in m[:20]) if m else "No files found."
            if "parameters" in data:
                p = data["parameters"]
                return p.get("answer") or p.get("message") or json.dumps(data, indent=2)
            return json.dumps(data, indent=2)

        if isinstance(data, list):
            lines = []
            for item in data[:8]:
                if isinstance(item, dict):
                    title = item.get("title", "")
                    link  = item.get("link", "") or item.get("url", "")
                    # The snippet is the only part of a search result that
                    # carries an ACTUAL ANSWER ("Python 3.14.6 is the latest
                    # stable release"). Dropping it meant answer synthesis
                    # saw nothing but titles and URLs, so a question like
                    # "what's the current version" was unanswerable no matter
                    # how good the model was -- every B3 run in the
                    # 2026-08-01 eval failed on exactly this.
                    snippet = (item.get("snippet") or item.get("body") or "").strip()
                    parts = [f"• {title}"]
                    if snippet:
                        parts.append(f"  {snippet}")
                    if link:
                        parts.append(f"  {link}")
                    lines.append("\n".join(parts))
                else:
                    lines.append(f"• {item}")
            return "\n".join(lines)

        if isinstance(data, str):
            try:
                parsed = json.loads(data)
                if isinstance(parsed, dict) and "parameters" in parsed:
                    p = parsed["parameters"]
                    return p.get("answer") or p.get("message") or data
            except (json.JSONDecodeError, TypeError):
                pass
            return data

        return str(data)

    def _synthesize_final_answer(self, user_input: str, state) -> str:
        """
        Turns accumulated tool observations into one natural-language
        answer, instead of relying on the LLM to notice the task is done
        and self-initiate `final_answer` on its own next planner turn.

        This is the fix for the "Reached max steps (15)" bug on plain
        search queries: a local 7B model doesn't reliably choose
        final_answer just because a search succeeded — it would often
        keep calling tools (or the same tool again) until the loop ran
        out of steps, discarding a perfectly good search result the
        whole time. Called both when the task graph confirms every
        planned step is done, and as a last-resort fallback if max_steps
        is reached anyway, so the user gets a real answer instead of a
        bare "Reached max steps" message.
        """
        observations = []
        for obs in state.observations:
            if obs.get("status") == "success":
                formatted = self._format_output(obs.get("data"), obs.get("tool", ""))
                if formatted:
                    observations.append((obs.get("tool", ""), formatted))

        if not observations:
            # Every tool failed. Reporting the actual error beats the old
            # blanket "I wasn't able to complete this task", which the
            # 2026-08-03 eval produced for a missing file whose error had
            # been captured perfectly well (B5 run 3).
            last_error = next(
                (o.get("error") for o in reversed(state.observations)
                 if o.get("status") == "error" and o.get("error")), None
            )
            if last_error:
                return f"\u2717 {last_error}"
            return "I wasn't able to complete this task."

        # A single non-search result (write_file, run_python, etc.) is
        # already a clear, direct answer on its own — no need to spend an
        # extra LLM call rephrasing "✓ Saved: report.txt".
        used_search = any(t in _SEARCH_TOOLS for t, _ in observations)
        if len(observations) == 1 and not used_search:
            return observations[0][1]

        tool_results = "\n".join(f"[{tool}] {text}" for tool, text in observations)
        raw_fallback = "\n\n".join(text for _, text in observations)
        try:
            answer = self.responder.generate(user_input, tool_results)
            answer = (answer or "").strip()
            # ResponseGenerator returns LLM errors as ordinary text rather
            # than raising, so a failed synthesis call used to be handed to
            # the user verbatim ("LLM request failed: ..."), throwing away
            # perfectly good tool output that was already in hand.
            if not answer or self._is_llm_failure(answer):
                logger.warning("Synthesis unusable (%s) -- returning raw tool output",
                               answer[:80] if answer else "empty")
                return raw_fallback
            return answer
        except Exception as exc:
            logger.warning("Answer synthesis failed, falling back to raw output: %s", exc)
            return raw_fallback

    @staticmethod
    def _is_llm_failure(text: str) -> bool:
        """True if `text` is an LLMRouter error string rather than a real answer."""
        low = (text or "").strip().lower()
        return low.startswith(("llm request failed", "model spent its whole token"))

    def _finish(self, user_input: str, answer: str, state=None) -> str:
        """
        Single exit point for every handle_task() return: records the
        result for handle_chat()'s "previous task" context, persists the
        turn to memory, and — new — snapshots last_trace from the task
        state so a caller (the GUI) can show what actually happened
        without re-deriving it from log lines.
        """
        self._last_task_result = answer
        self._last_task_input  = user_input
        if state is not None:
            self.last_trace = {
                "mode": "task",
                "task_id": self.current_task_id,
                "steps": state.steps_taken,
                "tool_calls": [
                    {"tool": o.get("tool", ""), "status": o.get("status", "")}
                    for o in state.observations
                ],
                "task_graph": state.task_graph.to_dict() if state.task_graph else None,
            }
        self.memory.add(user_input, answer)
        return answer

    def _get_memory_context(self, user_input: str) -> str:
        try:
            k = cfg.get("memory.retrieval_k", 3)
            return "\n".join(self.memory.retrieve(user_input, k=k))
        except Exception as exc:
            logger.warning("Memory retrieval failed: %s", exc)
            return ""

    # ------------------------------------------------------------------ #
    #  Chat mode                                                           #
    # ------------------------------------------------------------------ #

    def _pending_news(self) -> str:
        """
        What background work has produced since the user last looked.

        Surfaced *proactively* — Arbiter knows its missions finished and its
        watched topics moved, so it should say so rather than wait to be
        asked. Deliberately once per conversation and only when there is
        something real: a greeting that always claims news is noise.
        """
        try:
            from core import notifications
            if self._announced_news:
                return ""
            line = notifications.summary_line()
            if line:
                self._announced_news = True
            return line
        except Exception:
            return ""

    def handle_chat(self, user_input: str) -> str:
        self._emit("status", stage="thinking")
        memory_context = self._get_memory_context(user_input)

        task_context = ""
        if self._last_task_result is not None:
            task_context = (
                f"\nPrevious task: {self._last_task_input}\n"
                f"Result: {self._format_output(self._last_task_result)}\n"
            )

        prompt = (
            f"{SYSTEM_PROMPT_CHAT}\n\n"
            f"Past Context:\n{memory_context}\n"
            f"{task_context}\n"
            f"User: {user_input}\n\n"
            "Respond naturally and helpfully."
        )

        news = self._pending_news()
        if news:
            prompt += (
                f"\n\nBACKGROUND WORK FINISHED WHILE THEY WERE AWAY: {news}.\n"
                "Mention this naturally at the END of your reply, in one "
                "sentence, and offer to show it now or later. Do not lead "
                "with it and do not invent detail beyond what is stated.")

        response = self.llm.chat(prompt)
        if self._is_llm_failure(response):
            logger.warning("Chat call failed: %s", response[:120])
            self.last_trace = {"mode": "chat", "error": response}
            return ("I couldn't reach the language model just now. "
                    "Check that Ollama is running, then try again.")
        self.memory.add(user_input, response)
        self.last_trace = {"mode": "chat"}
        return self._format_output(response)

    # ------------------------------------------------------------------ #
    #  Unified task loop                                                   #
    # ------------------------------------------------------------------ #

    def handle_task(self, user_input: str) -> str:
        memory_context = self._get_memory_context(user_input)
        logger.info("Task: %s", user_input)

        # Give the Reasoner the *immediately previous* task explicitly,
        # separate from semantic memory. Live logs (2026-07-11) showed a
        # follow-up like "can you write it in python instead and run it?"
        # getting its intent hijacked by an older, semantically-similar
        # conversation pulled from vector memory ("write a hello world
        # script"), because the Reasoner had no way to tell "what we were
        # just doing" apart from "something similar we once did".
        # Two tiers of context, and a decision about whether the second one
        # should be shown at all.
        followup = _is_followup(user_input) and bool(self._last_task_input)
        context_parts = []
        if self._last_task_input:
            context_parts.append(
                "IMMEDIATELY PREVIOUS REQUEST (use this to resolve 'it', "
                "'instead', 'again', 'that'):\n"
                f"  Request: {self._last_task_input}\n"
                f"  Result: {str(self._last_task_result)[:300]}"
            )
        if followup:
            # Suppress semantic memory entirely. A follow-up's referent is
            # the previous turn by definition; older conversations that
            # merely resemble it are pure noise, and the eval showed them
            # winning often enough to answer "write it in python" with an
            # unrelated hello-world script.
            context_parts.append(
                "This message refers back to the request above. Resolve every "
                "pronoun against it. Do NOT introduce any topic that is not in "
                "the current message or that previous request."
            )
            logger.info("Follow-up detected — semantic memory suppressed for reasoning")
        elif memory_context:
            context_parts.append(
                "Older related conversations (weak reference only — never "
                "copy these as the current intent):\n" + memory_context
            )
        reasoner_context = "\n\n".join(context_parts)

        self._emit("status", stage="reasoning")
        reasoning = self.reasoner.reason(user_input, context=reasoner_context)
        logger.info("Intent: %s | Sequence: %s",
                    reasoning.true_intent, reasoning.tool_sequence)
        self._emit("plan", intent=reasoning.true_intent,
                   sequence=list(reasoning.tool_sequence or []))

        # Stable id so every change this task makes can be rolled back
        # together: `undo_changes(task_id=...)` or /api/undo.
        task_id = uuid.uuid4().hex[:12]
        self.current_task_id = task_id
        self.tool_executor.task_id = task_id

        state = TaskState(user_request=reasoning.corrected_input or user_input)
        state.conversation_context = memory_context
        state.set_reasoning(reasoning)
        state.set_goal(reasoning.true_intent, ["non-empty result"])
        state.set_task_graph(TaskGraph.from_tool_sequence(reasoning.tool_sequence))

        premature_answers = 0

        while state.steps_taken < self.max_steps:

            if self.cancel_requested:
                self.cancel_requested = False
                logger.info("Cancellation requested — stopping at step %d", state.steps_taken)
                if state.observations:
                    answer = self._synthesize_final_answer(user_input, state)
                    return self._finish(user_input, f"(Stopped early.)\n\n{answer}", state)
                return self._finish(user_input, "Stopped before any action was taken.", state)

            self._emit("status", stage="planning")
            candidates = self.planner.propose(state)
            candidates = self._resolve_paths(candidates)
            candidates = self._sanitise_candidates(candidates, state)

            valid = []
            for action in candidates:
                ok, corrected, err = self.validator.validate(action)
                if ok:
                    valid.append(corrected)
                else:
                    logger.debug("Dropped: %s — %s", action, err)

            if not valid:
                # The eval run (2026-08-01) returned this bare string for
                # every task whose last tool errored -- a blocked command, a
                # missing file -- discarding the actual error the user needed
                # to see and looking like a hallucination. If anything has
                # been observed, report that instead of a generic shrug.
                last_error = next(
                    (o.get("error") for o in reversed(state.observations)
                     if o.get("status") == "error" and o.get("error")), None
                )
                if last_error:
                    logger.info("No valid action; reporting last tool error instead")
                    return self._finish(user_input, f"\u2717 {last_error}", state)
                if state.observations:
                    return self._finish(
                        user_input, self._synthesize_final_answer(user_input, state), state
                    )
                return self._finish(
                    user_input,
                    "I couldn't determine a valid action for that. Try rephrasing it.",
                    state,
                )

            action = self.critic.evaluate(state, valid)
            tool   = action["action"]
            params = action.get("parameters", {})

            # final_answer is a control-flow signal from the LLM, not a
            # registered tool — it must never be routed through
            # ToolExecutor (which would report "tool not found", get
            # treated as a failed step, and silently discard the answer
            # text after enough retries).
            if tool == "final_answer":
                # Refuse to answer from the model's own memory when the user
                # asked for an action and nothing has been done yet. The
                # 2026-08-03 eval caught this: "search the web for the current
                # version of python" was answered "Python 3.12.4, released
                # October 15, 2024" with zero tool calls -- confidently, from
                # stale training data. This became reachable only after
                # final_answer stopped being rejected by the validator, so it
                # is a new failure mode rather than an old one.
                #
                # Bounded at two retries: a model that insists on answering
                # directly is eventually allowed to, because burning all 15
                # steps arguing with it serves nobody.
                if (not state.observations
                        and state.task_graph and state.task_graph.pending_count()
                        and premature_answers < 2):
                    premature_answers += 1
                    logger.warning(
                        "Rejected final_answer before any tool ran (attempt %d); "
                        "plan still has %d pending step(s)",
                        premature_answers, state.task_graph.pending_count(),
                    )
                    state.add_reflection(
                        "Do not answer from memory -- the request requires "
                        "using a tool. Execute the planned step."
                    )
                    state.increment_step()
                    continue

                answer = (params.get("answer") or "").strip()
                # An empty final_answer used to become a bare "Done." --
                # throwing away every observation gathered so far. If the
                # model (or the planner fallback) signals completion without
                # supplying text, build the answer from what actually
                # happened instead.
                if not answer:
                    answer = (self._synthesize_final_answer(user_input, state)
                              if state.observations else "Done.")
                logger.info("Step %d | final_answer", state.steps_taken)
                if state.task_graph:
                    for t in state.task_graph.get_ready_tasks():
                        state.task_graph.mark(t.id, "skipped")
                return self._finish(user_input, answer, state)

            # Pure delay step (type_text with only a delay, no text/hotkey)
            if tool == "type_text":
                delay  = _safe_float(params.get("delay"), 0.0)
                text   = params.get("text", "")
                hotkey = params.get("hotkey", "")
                if delay > 0 and not text and not hotkey:
                    logger.info("Step %d | delay %.1fs", state.steps_taken, delay)
                    time.sleep(delay)
                    state.add_tool_call(tool)
                    state.add_observation({"tool": tool, "status": "success", "data": None, "error": None})
                    if state.task_graph:
                        state.task_graph.mark_next_matching(tool, "complete")
                    state.increment_step()
                    continue

            logger.info("Step %d | %s | %s", state.steps_taken, tool, params)

            self._emit("tool_start", tool=tool, params=params, step=state.steps_taken)
            result = self.tool_executor.execute(tool, params)
            self._emit("tool_end", tool=tool, status=result.get("status", ""),
                       error=result.get("error"), step=state.steps_taken)
            state.add_tool_call(tool)
            state.add_observation(result)

            if state.task_graph:
                graph_status = "complete" if result["status"] == "success" else "failed"
                state.task_graph.mark_next_matching(tool, graph_status, result.get("data"))
                logger.debug("Task graph: %s", state.task_graph.to_dict())

                # Once every planned step is done (or skipped), the task
                # graph is authoritative — stop and synthesize instead of
                # spending another planner round-trip hoping the LLM
                # calls final_answer itself. This is what actually fixes
                # both the "stops after write_file, never opens/runs the
                # file" bug (graph wasn't done, so we didn't used to check
                # this) and the "runs to max_steps on a single search"
                # bug (graph WAS done after one step, but nothing ever
                # noticed).
                if state.task_graph.tasks and state.task_graph.is_complete():
                    self._emit("status", stage="synthesizing")
                    answer = self._synthesize_final_answer(user_input, state)
                    logger.info("Step %d | task graph complete — synthesized answer", state.steps_taken)
                    return self._finish(user_input, answer, state)

            decision = self.reflector.evaluate(state)
            state.add_reflection(decision)
            logger.info("Decision: %s", decision)

            if decision == "COMPLETE":
                output = result.get("data")
                formatted = self._format_output(output, tool)
                return self._finish(user_input, formatted, state)

            if decision == "FAIL":
                output = result.get("data")
                if output:
                    return self._finish(user_input, self._format_output(output, tool), state)
                return self._finish(
                    user_input, "Task failed. Check logs/arbiter.log for details.", state
                )

            state.increment_step()

        # Last resort: don't hand back a bare "Reached max steps" -- try to
        # salvage a real answer from whatever observations were gathered
        # before the loop ran out, so a genuinely difficult task at least
        # returns partial results instead of nothing.
        self._emit("status", stage="synthesizing")
        answer = self._synthesize_final_answer(user_input, state)
        logger.warning("Reached max steps (%d) -- returning best-effort synthesis", self.max_steps)
        return self._finish(user_input, answer, state)

    # ------------------------------------------------------------------ #
    #  Entry point                                                         #
    # ------------------------------------------------------------------ #

    def run(self, user_input: str) -> str:
        self.cancel_requested = False
        if not self.router.requires_tool(user_input):
            return self.handle_chat(user_input)
        return self.handle_task(user_input)
