# NOTE (robustness pass, see ROBUSTNESS_PLAN.md): despite the filename
# "expert_router", this file actually contains CuriosityEngine, not an
# expert-routing system — likely a naming mix-up from an earlier refactor.
# It is NOT currently instantiated anywhere (core/scheduler.py accepts a
# curiosity_engine dependency but nothing in main.py constructs one or
# starts the scheduler). Left in place rather than deleted (file deletion
# isn't available in this workspace). When Phase 7 (curiosity engine) is
# actually built, either rename this file to curiosity_engine.py or build
# the real expert-router/executive-controller design from Phase 8 of the
# doc separately — don't conflate the two.

from core.logger import get_logger

logger = get_logger("curiosity_engine")


class CuriosityEngine:
    """
    Proactively ingests web content into the knowledge engine during idle time.
    Triggered by the Scheduler when CPU is idle.
    """

    def __init__(self, llm, knowledge_engine, tool_executor):
        self.llm = llm
        self.knowledge = knowledge_engine
        self.executor = tool_executor

    def run(self, sources: list):
        for source in sources:
            result = self.executor.execute("read_webpage", {"url": source})

            if result["status"] != "success":
                logger.warning("CuriosityEngine: failed to fetch %s — %s",
                               source, result.get("error"))
                continue

            content = result["data"]
            self.knowledge.ingest(content, source)
            logger.info("CuriosityEngine: ingested %s", source)
