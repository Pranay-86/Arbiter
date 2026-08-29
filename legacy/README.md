# legacy/

Code that is **not part of the running system**. Nothing here is imported by
`main.py`, `main_gui.py`, or anything they reach.

A 2026-08-03 external review counted ten dead or legacy modules sitting in
the active package tree and called it what it is: clutter that inflates the
line count, confuses readers, and blurs the line between "built" and
"working". They are collected here so that the active namespace contains
only code that runs.

| File | Why it is here | To revive it |
|---|---|---|
| `emotion_engine.py` | Phase 9 fragment, never instantiated | Wire into `AgentLoop`; decide what it gates |
| `curiosity_engine.py` | **SUPERSEDED 2026-08-03** — Phase 7 is built as `agent/curiosity_engine.py`. This was a bare class definition with no pipeline. | Nothing to revive |
| `goal_generator.py` | Superseded — `AgentLoop` sets goals from the Reasoner | Only if goals become independent of reasoning |
| `query_rewriter.py` | Never instantiated | Could sit in front of `search_web` |
| `scheduler.py` | **SUPERSEDED 2026-08-03** — rewritten as `core/scheduler.py` for Phase 7 (daemon thread, stop event, non-blocking idle check). Kept only as a record of the original. | Nothing to revive; use `core/scheduler.py` |
| `tool_prompt_builder.py` | Dead — only consumer was `LLMRouter.generate_action()` | Both would need reviving together |
| `knowledge_graph.py` | Built, never wired into ingestion | Call from `KnowledgeEngine.ingest()` |
| `knowledge_extractor.py` | Built, never wired into ingestion | Same |
| `gui_interface.py` | Superseded by the web interface | Needs PyQt6; unmaintained |

Moving a file back into the tree is the whole revival cost — none of these
were deleted, and none of their history was lost.

**Two entries are now superseded rather than dormant.** Phase 7 (Curiosity
Engine) needed a scheduler, so `scheduler.py` was rewritten from scratch
rather than revived — the original could not be stopped once started, which
is why nothing ever started it. `curiosity_engine.py` here was a class
definition with no pipeline; the working one lives in `agent/`.
