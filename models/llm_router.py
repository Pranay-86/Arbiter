import re
import requests

from config.config_loader import cfg
from core.exceptions import LLMError


class ReasoningOverflow(LLMError):
    """Model emitted only chain-of-thought and no final answer."""


# Substrings Ollama (and compatible servers) use when a model cannot think.
_THINK_REJECTION_MARKERS = (
    "does not support thinking", "does not support think",
    "thinking is not supported", "unknown field \"think\"",
    "unsupported parameter", "invalid option: think", "\"think\"",
)


def _looks_like_think_rejection(exc) -> bool:
    """
    True if `exc` looks like the server refusing the `think` parameter.

    Errs on the side of retrying: a 400-class response to a request that
    carried `think` is retried once without it. A genuine bad request will
    simply fail again and surface normally.
    """
    text = str(exc).lower()
    if any(marker in text for marker in _THINK_REJECTION_MARKERS):
        return True
    response = getattr(exc, "response", None)
    if response is not None:
        try:
            body = (response.text or "").lower()
            if any(marker in body for marker in _THINK_REJECTION_MARKERS):
                return True
        except Exception:
            pass
        if getattr(response, "status_code", 0) in (400, 404, 422, 500):
            return True
    return False
from core.logger import get_logger
from core.llm_parsing import parse_single_action

logger = get_logger("llm_router")


class LLMRouter:
    """
    LLM abstraction layer.  All connection details come from settings.yaml.
    Supports Ollama (default), and is structured for easy extension to
    OpenAI or Anthropic by swapping _build_payload / _parse_response.
    """

    def __init__(self, registry=None):
        self.registry = registry

        self.provider   = cfg.get("models.provider", "ollama")
        self.base_url   = cfg.get("models.base_url", "http://localhost:11434").rstrip("/")
        self.model      = cfg.get("models.default_model", "gpt-oss:20b")
        self.temperature = cfg.get("models.temperature", 0.2)
        self.max_tokens  = cfg.get("models.max_tokens", 2048)
        self.stream      = cfg.get("models.stream", False)
        self.identity    = cfg.get("models.identity_name", "Arbiter")
        self.forbidden   = cfg.get("models.forbidden_identity_words", [])

        # Was hardcoded at 60s. A reasoning MoE model (gpt-oss:20b, qwen3)
        # routinely spends longer than that on a single call -- especially
        # the very first one after startup, which also pays the model-load
        # cost. Exceeding it surfaced as "LLM request failed", i.e. a
        # working setup looking broken. Now driven by agent.timeout.
        self.timeout     = cfg.get("agent.timeout", 120)

        # Reasoning-effort control. gpt-oss ONLY accepts the strings
        # "low"/"medium"/"high" (booleans are ignored for it); most other
        # thinking models accept booleans or the same levels. Without this
        # the model defaults to high effort and routinely burns its entire
        # num_predict budget on the analysis channel, emitting no final
        # answer at all -- which is exactly what the 2026-08-01 eval run
        # showed on 8 of 12 tests. Set to "" / null to omit the field
        # entirely for models that don't understand it.
        self.reasoning_effort = cfg.get("models.reasoning_effort", "low")

        # Not every model accepts a `think` parameter. Ollama rejects the
        # request outright for models without a thinking mode, which took
        # Arbiter from "works" to "every single call fails" the moment a
        # non-thinking model was configured -- discovered 2026-08-03 when a
        # qwen2.5:7b comparison run scored 10/24 with the LLM unreachable on
        # all 42 turns. Rather than hardcode a list of thinking models (which
        # rots), probe once per model and remember.
        self._think_supported = True

        self._endpoint = self._resolve_endpoint()

    # ------------------------------------------------------------------ #
    #  Endpoint resolution                                                 #
    # ------------------------------------------------------------------ #

    def _resolve_endpoint(self) -> str:
        routes = {
            "ollama":    f"{self.base_url}/api/generate",
            "openai":    f"{self.base_url}/v1/chat/completions",
            "anthropic": f"{self.base_url}/v1/messages",
        }
        if self.provider not in routes:
            raise LLMError(f"Unknown provider '{self.provider}'. "
                           "Valid: ollama, openai, anthropic")
        return routes[self.provider]

    # ------------------------------------------------------------------ #
    #  Payload builders (one per provider)                                 #
    # ------------------------------------------------------------------ #

    def _build_payload(self, prompt: str) -> dict:
        if self.provider == "ollama":
            payload = {
                "model":  self.model,
                "prompt": prompt,
                "stream": self.stream,
                "options": {
                    "temperature": self.temperature,
                    "num_predict": self.max_tokens,
                },
            }
            if self.reasoning_effort and self._think_supported:
                payload["think"] = self.reasoning_effort
            return payload
        if self.provider == "openai":
            return {
                "model": self.model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": self.temperature,
                "max_tokens": self.max_tokens,
            }
        if self.provider == "anthropic":
            return {
                "model": self.model,
                "max_tokens": self.max_tokens,
                "messages": [{"role": "user", "content": prompt}],
            }

    def _parse_response(self, data: dict) -> str:
        if self.provider == "ollama":
            if "response" not in data:
                raise LLMError(f"Unexpected Ollama response: {data}")
            text = data["response"]
            # Reasoning models (gpt-oss, qwen3, deepseek-r1) return their
            # chain-of-thought in a separate `thinking` field. We only ever
            # want the final answer here -- but if `response` came back
            # empty while `thinking` has content, the model spent its whole
            # token budget reasoning and never emitted a final channel.
            # Returning "" there produces a silent blank reply; surfacing it
            # as an error at least says what actually happened.
            if not (text or "").strip() and (data.get("thinking") or "").strip():
                raise ReasoningOverflow(
                    "Model spent its whole token budget reasoning and never "
                    "emitted a final answer."
                )
            return text
        if self.provider == "openai":
            return data["choices"][0]["message"]["content"]
        if self.provider == "anthropic":
            return data["content"][0]["text"]
        raise LLMError(f"No response parser for provider '{self.provider}'")

    # ------------------------------------------------------------------ #
    #  Core request                                                        #
    # ------------------------------------------------------------------ #

    def _request(self, prompt: str, _retry: bool = True) -> str:
        payload = self._build_payload(prompt)
        try:
            resp = requests.post(self._endpoint, json=payload, timeout=self.timeout)
            resp.raise_for_status()
            data = resp.json()
        except requests.RequestException as exc:
            # A model without a thinking mode rejects `think` at the request
            # level. Detect it once, drop the parameter, and carry on rather
            # than failing every call for the rest of the process's life.
            if (self._think_supported and self.reasoning_effort
                    and "think" in payload and _looks_like_think_rejection(exc)):
                logger.warning(
                    "Model %r does not accept a 'think' parameter — disabling "
                    "reasoning-effort control for it and retrying.", self.model)
                self._think_supported = False
                return self._request(prompt, _retry=_retry)
            logger.error("LLM request failed: %s", exc)
            raise LLMError(str(exc)) from exc

        try:
            text = self._parse_response(data)
        except ReasoningOverflow:
            # The model thought itself out of budget. Rather than handing
            # the user an error string (which the eval run surfaced as the
            # literal answer text on 8 tests), retry once with double the
            # token budget and minimum reasoning effort. One extra call
            # beats a dead turn.
            if not _retry:
                raise
            logger.warning(
                "Reasoning overflow -- retrying with num_predict=%d, think=low",
                self.max_tokens * 2,
            )
            saved_tokens, saved_effort = self.max_tokens, self.reasoning_effort
            self.max_tokens = saved_tokens * 2
            if self.reasoning_effort:
                self.reasoning_effort = "low"
            try:
                return self._request(prompt, _retry=False)
            finally:
                self.max_tokens, self.reasoning_effort = saved_tokens, saved_effort

        return self._enforce_identity(text)

    # ------------------------------------------------------------------ #
    #  Public API                                                          #
    # ------------------------------------------------------------------ #

    def chat(self, message: str) -> str:
        """Free-form chat.  Returns natural language string."""
        try:
            return self._request(message)
        except LLMError as exc:
            return f"LLM request failed: {exc}"

    # `generate_action()` used to live here. It was dead code from the day
    # it was written -- nothing ever called it -- and it was the only
    # consumer of agent/tool_prompt_builder.py. Both removed 2026-08-03;
    # the builder now lives in legacy/. Structured actions come from
    # PlannerAgent, which prompts through `chat()` like everything else.

    # ------------------------------------------------------------------ #
    #  Helpers                                                             #
    # ------------------------------------------------------------------ #

    def _enforce_identity(self, response: str) -> str:
        """
        Rewrite first-person model-name leakage ("I am ChatGPT") without
        mangling legitimate prose.

        The old implementation replaced EVERY occurrence of a forbidden word
        anywhere in the response. Asking about the OpenAI API returned
        paragraphs with "OpenAI" silently rewritten to "Arbiter", and code
        containing `import openai` came back broken. The point of this filter
        is to stop the model claiming a false identity, not to censor a
        vocabulary.

        So a replacement now happens only where the word is genuinely making
        an identity claim: "I am X", "I'm X", "as X", "this is X",
        "you are talking to X", "my name is X", "I was created by X".
        Everything else is left exactly as written.
        """
        if not response:
            return response

        for word in self.forbidden:
            if not word or word.lower() not in response.lower():
                continue
            escaped = re.escape(word)
            # Phrases that assert an identity, with the model name in group 2.
            claim_patterns = [
                rf"\b(i\s+am|i'm|iam)\s+({escaped})\b",
                rf"\b(my\s+name\s+is)\s+({escaped})\b",
                rf"\b(this\s+is)\s+({escaped})\b",
                rf"\b(you(?:'re|\s+are)\s+(?:talking|speaking|chatting)\s+(?:to|with))\s+({escaped})\b",
                rf"\b(i\s+was\s+(?:created|made|built|developed|trained)\s+by)\s+({escaped})\b",
                rf"\b(i\s+am\s+an?\s+(?:ai|assistant|model)\s+(?:created|made|built|trained)\s+by)\s+({escaped})\b",
                rf"\b(as)\s+({escaped}),",
            ]
            for pattern in claim_patterns:
                response = re.sub(
                    pattern,
                    lambda m: f"{m.group(1)} {self.identity}",
                    response, flags=re.IGNORECASE)

            # A phrase that is itself the whole claim (e.g. the configured
            # "i was created by") is replaced wholesale, as before.
            if " " in word and word.lower() in response.lower():
                response = re.sub(escaped, f"I am {self.identity}", response,
                                  flags=re.IGNORECASE)
        return response

    @staticmethod
    def _parse_action(text: str) -> dict:
        """Parse JSON action from LLM output, with fallback."""
        return parse_single_action(text)
