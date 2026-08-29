from models.llm_router import LLMRouter
from agent.prompts import SYSTEM_PROMPT_CHAT


class ResponseGenerator:
    """
    Synthesizes a natural-language answer from tool results.
    Previously broken: called self.llm.generate() which didn't exist.
    Now correctly uses self.llm.chat().
    """

    def __init__(self, llm: LLMRouter):
        self.llm = llm

    def generate(self, query: str, tool_results) -> str:
        identity = self.llm.identity

        prompt = (
            f"{SYSTEM_PROMPT_CHAT}\n\n"
            f"The user asked:\n{query}\n\n"
            "Retrieved information (tool results; snippets may conflict or "
            f"be outdated):\n{tool_results}\n\n"
            f"Write the answer as {identity}, following these rules:\n"
            "1. If sources conflict, trust the most authoritative and most "
            "recent one: official project/vendor pages beat blogs and "
            "aggregators; newer dates beat older ones.\n"
            "2. Give ONE decisive answer. Do not hedge between several "
            "candidate answers; mention an alternative only if the sources "
            "are genuinely unresolvable.\n"
            "3. For time-sensitive facts (versions, prices, holders of a "
            "position), anchor the answer with 'as of' the most recent date "
            "visible in the results.\n"
            "4. If a tool produced concrete output -- program stdout, file "
            "contents, search snippets, a computed value -- INCLUDE THAT "
            "OUTPUT IN YOUR ANSWER. Never tell the user to look in a "
            "console window, a file, or elsewhere for a result you were "
            "already given; they cannot see those, they only see you.\n"
            "5. Do not list raw links unless necessary. Explain naturally "
            "and concisely."
        )

        return self.llm.chat(prompt)
