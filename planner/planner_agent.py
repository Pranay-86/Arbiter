import json
import re
from agent.prompts import SYSTEM_PROMPT_TOOLS
from core.logger import get_logger
from core.llm_parsing import extract_action_list

logger = get_logger("planner_agent")

_KNOWN_PAPERS = {
    "attention is all you need":    "https://arxiv.org/pdf/1706.03762",
    "bert":                         "https://arxiv.org/pdf/1810.04805",
    "gpt-3":                        "https://arxiv.org/pdf/2005.14165",
    "resnet":                       "https://arxiv.org/pdf/1512.03385",
    "deep residual learning":       "https://arxiv.org/pdf/1512.03385",
    "generative adversarial":       "https://arxiv.org/pdf/1406.2661",
    "language models are few shot": "https://arxiv.org/pdf/2005.14165",
}


class PlannerAgent:

    def __init__(self, llm, registry, knowledge):
        self.llm      = llm
        self.registry = registry
        self.knowledge = knowledge

    def propose(self, state) -> list:
        """
        Propose next actions using the ReasoningResult attached to state.
        The planner works from reasoned intent, not raw user input.
        """
        reasoning = getattr(state, "reasoning", None)

        # --- Use first_action from Reasoner if available and not yet tried ---
        if reasoning and reasoning.first_action and not state.tool_history:
            action = reasoning.first_action
            tool   = action.get("action", "")
            if tool and self.registry.get_tool(tool):
                logger.info("Planner: using Reasoner's first_action: %s", action)
                return [action]

        # --- Short-circuit: known paper URL ---
        if reasoning:
            paper_url = self._lookup_known_paper(reasoning.true_intent)
            if not paper_url:
                paper_url = self._lookup_known_paper(state.user_request)
        else:
            paper_url = self._lookup_known_paper(state.user_request)

        if paper_url and "download_paper" not in state.tool_history:
            logger.info("Planner: known paper shortcut → %s", paper_url)
            return [{"action": "download_paper", "parameters": {"url": paper_url}}]

        # --- Short-circuit: extract PDF from last search result ---
        shortcut = self._maybe_download_from_last_obs(state)
        if shortcut:
            return shortcut

        # --- Ask LLM with full reasoning context ---
        tools      = self.registry.list_tools()
        recent_obs = self._safe_obs(state)
        failed     = {o.get("tool") for o in state.observations if o.get("status") == "error"}

        reasoning_context = reasoning.to_context_string() if reasoning else f"User request: {state.user_request}"

        next_planned = state.task_graph.next_ready_task() if getattr(state, "task_graph", None) else None
        plan_hint = (
            f"\nNext planned step per the task graph: \"{next_planned.description}\" "
            f"(task #{next_planned.id}) — prefer this tool unless observations say otherwise.\n"
        ) if next_planned else ""

        prompt = (
            f"{SYSTEM_PROMPT_TOOLS}\n\n"
            "You are a planning agent. Use the reasoning below to decide the NEXT action.\n\n"
            f"=== REASONING ===\n{reasoning_context}\n================={plan_hint}\n"
            "Rules:\n"
            "- Follow the planned tool sequence from the reasoning\n"
            "- If a tool failed, skip it and use the next in sequence\n"
            "- Use EXACT parameter names as shown in the tool list\n"
            "- Use resolved entity values (e.g. corrected app names, URLs)\n"
            "- Never repeat a failed tool\n\n"
            f"Available tools: {tools}\n"
            f"Failed tools: {list(failed)}\n"
            f"Tool history: {state.tool_history}\n"
            f"Recent observations:\n{json.dumps(recent_obs, indent=2)}\n\n"
            "Return a JSON array of 1-2 next actions ONLY."
        )

        response  = self.llm.chat(prompt)
        candidates = self._parse_candidates(response)

        valid = [
            c for c in candidates
            if isinstance(c, dict)
            and isinstance(c.get("action"), str)
            and not isinstance(c.get("action"), dict)
        ]

        valid = self._filter_bad_downloads(valid)

        if not valid:
            logger.warning("Planner: parse failed, using smart fallback")
            return self._smart_fallback(state, failed, reasoning)

        return valid

    # ------------------------------------------------------------------ #

    def _lookup_known_paper(self, text: str) -> str:
        text_lower = (text or "").lower()
        for keyword, url in _KNOWN_PAPERS.items():
            if keyword in text_lower:
                return url
        return ""

    def _maybe_download_from_last_obs(self, state) -> list:
        if not state.observations:
            return []
        last = state.get_last_observation()
        if last["status"] != "success":
            return []
        if last.get("tool") not in ("search_arxiv", "search_web"):
            return []
        if "download_paper" in state.tool_history or "download_file" in state.tool_history:
            return []

        combined = ((state.goal or "") + " " + state.user_request).lower()
        if not any(w in combined for w in ("download", "get", "fetch", "paper", "save", "pdf")):
            return []

        data    = last.get("data", [])
        pdf_url = self._extract_best_pdf_url(data) if isinstance(data, list) else ""
        if pdf_url:
            return [{"action": "download_paper", "parameters": {"url": pdf_url}}]
        return []

    def _extract_best_pdf_url(self, results: list) -> str:
        for r in results:
            link = r.get("link", "") if isinstance(r, dict) else ""
            if "arxiv.org/pdf" in link:
                return link
        for r in results:
            link = r.get("link", "") if isinstance(r, dict) else ""
            if link.lower().endswith(".pdf"):
                return link
        for r in results:
            link = r.get("link", "") if isinstance(r, dict) else ""
            if "arxiv.org/abs/" in link:
                return link.replace("/abs/", "/pdf/")
        return ""

    def _filter_bad_downloads(self, candidates: list) -> list:
        filtered = []
        for c in candidates:
            if c.get("action") in ("download_paper", "download_file"):
                url = (c.get("parameters") or {}).get("url", "").strip()
                if not url:
                    logger.warning("Planner: dropping download with empty URL")
                    continue
            filtered.append(c)
        return filtered

    # Words that indicate the user actually wants academic literature.
    # Without this gate the fallback below treated *every* unparseable
    # planner response as a research task.
    _RESEARCH_WORDS = ("paper", "arxiv", "publication", "journal", "citation",
                       "study", "preprint", "research", "thesis")

    def _looks_like_research(self, state, reasoning) -> bool:
        text = " ".join(filter(None, [
            state.user_request,
            getattr(reasoning, "true_intent", "") if reasoning else "",
            getattr(reasoning, "corrected_input", "") if reasoning else "",
        ])).lower()
        return any(w in text for w in self._RESEARCH_WORDS)

    # Windows drive path, UNC path, or POSIX absolute path with an extension.
    _PATH_RE = re.compile(
        r"([A-Za-z]:\\[^\s\"']+|\\\\[^\s\"']+|/[^\s\"']+\.[A-Za-z0-9]{1,6})"
    )

    @classmethod
    def _extract_local_path(cls, text: str) -> str:
        """Return the first filesystem-looking path in `text`, else ''."""
        match = cls._PATH_RE.search(text or "")
        return match.group(1).rstrip(".,;:\"'") if match else ""

    def _smart_fallback(self, state, failed: set, reasoning) -> list:
        """
        Used when the planner LLM returns nothing parseable.

        This used to be hardcoded to search_arxiv -> search_web "<query>
        arxiv pdf" -> download_paper, a leftover from when Arbiter was a
        research-only agent. The 2026-08-01 eval showed the consequence:
        "write a python script that prints fibonacci numbers" fell back to
        searching arXiv, and a failed read_file did too. A fallback should
        continue the plan we already have, not change the subject.
        """
        # 1. The task graph already knows what was supposed to happen next.
        graph = getattr(state, "task_graph", None)
        planned = graph.next_ready_task() if graph else None
        if planned and planned.description not in failed:
            tool = self.registry.get_tool(planned.description)
            if tool:
                logger.info("Planner fallback: resuming planned step '%s'", planned.description)
                return [{"action": planned.description,
                         "parameters": self._guess_params(planned.description, state, reasoning)}]

        # 2. Research-shaped tasks keep the old paper-hunting behaviour.
        if self._looks_like_research(state, reasoning):
            for obs in reversed(state.observations):
                if obs.get("status") == "success" and isinstance(obs.get("data"), list):
                    url = self._extract_best_pdf_url(obs["data"])
                    if url:
                        return [{"action": "download_paper", "parameters": {"url": url}}]
            if "search_arxiv" not in failed and "search_arxiv" not in state.tool_history:
                query = (reasoning.corrected_input if reasoning else state.user_request)
                return [{"action": "search_arxiv", "parameters": {"query": query}}]

        # 3. Anything already observed is better than an unrelated tool call:
        #    end the task and let the loop synthesize from what we have.
        if state.observations:
            logger.info("Planner fallback: no plan left, finishing with observations")
            return [{"action": "final_answer", "parameters": {"answer": ""}}]

        # 4. Nothing observed and nothing planned. A web search is the
        #    least-surprising default for an unknown request -- but NOT when
        #    the request names a local file. The 2026-08-03 eval caught
        #    "read the file C:\does_not_exist_12345.txt" falling through to
        #    search_web, which returned Stack Overflow links about displaying
        #    files in CMD as the answer to a file-read request.
        local_path = self._extract_local_path(state.user_request)
        if local_path and "read_file" not in failed and "read_file" not in state.tool_history:
            logger.info("Planner fallback: request names a local path, reading it")
            return [{"action": "read_file", "parameters": {"path": local_path}}]

        if "search_web" not in failed and "search_web" not in state.tool_history:
            query = (reasoning.true_intent if reasoning else state.user_request)
            return [{"action": "search_web", "parameters": {"query": query}}]

        return [{"action": "final_answer",
                 "parameters": {"answer": "I was unable to complete this task after multiple attempts."}}]

    @staticmethod
    def _last_written_path(state) -> str:
        """Path of the most recent successful write_file, if any."""
        for obs in reversed(state.observations):
            if obs.get("tool") == "write_file" and obs.get("status") == "success":
                data = obs.get("data") or {}
                if isinstance(data, dict) and data.get("path"):
                    return str(data["path"])
        return ""

    @classmethod
    def _guess_params(cls, tool_name: str, state, reasoning) -> dict:
        """
        Parameters for resuming a planned step when the planner LLM produced
        nothing usable.

        Returning {} here is worse than useless for tools that require an
        argument: the 2026-08-01 eval showed a resumed `run_command` firing
        with no command at all, so "write a fibonacci script and run it"
        answered "No command provided." The common case -- write_file
        followed by run/open -- is fully recoverable from the observation
        history, so reconstruct it rather than guessing.
        """
        entities = getattr(reasoning, "entities", {}) or {}
        query = (getattr(reasoning, "corrected_input", "") or state.user_request)

        if tool_name in ("search_web", "search_arxiv", "search_youtube",
                         "search_knowledge", "search_files"):
            return {"query": query}

        written = cls._last_written_path(state)

        if tool_name == "run_command":
            if written:
                if written.lower().endswith(".py"):
                    return {"command": f'python "{written}"'}
                return {"command": f'"{written}"'}
            return {"command": entities.get("command", "")}

        if tool_name == "run_python":
            # run_python needs source, not a path -- read back what we wrote.
            if written and written.lower().endswith(".py"):
                try:
                    from pathlib import Path as _P
                    return {"code": _P(written).read_text(encoding="utf-8")}
                except Exception:
                    pass
            return {"code": ""}

        if tool_name in ("open_file", "read_file") and written:
            return {"path": written}

        for key in ("path", "file", "url", "app", "command"):
            if key in entities:
                return {key: entities[key]}
        return {}

    def _safe_obs(self, state) -> list:
        result = []
        for obs in state.observations[-2:]:
            safe = dict(obs)
            if len(str(safe.get("data", ""))) > 400:
                safe["data"] = str(safe["data"])[:400] + "...(truncated)"
            result.append(safe)
        return result

    def _parse_candidates(self, text: str) -> list:
        return extract_action_list(text)
