# Arbiter — Testing Checklist

Covers everything changed across the robustness pass (Phases A, B, C). Grouped by area, each item says what to do, what should happen, and what regression it's guarding against. Work through in order — step 0 matters before anything else will behave sensibly.

## 0. Before you start: the embedding model changed

`memory_db` almost certainly has old vectors embedded with `all-MiniLM-L6-v2`. All new writes use `BAAI/bge-small-en-v1.5` instead. Both produce 384-dim vectors, so nothing will error — but old and new vectors live in different semantic spaces, so similarity search across them will be quietly wrong (won't crash, just won't retrieve what it should).

Pick one:
- **Clean start (recommended for testing):** delete/rename the `memory_db/` folder before your first run so everything gets re-embedded consistently with BGE.
- **Keep old data:** accept that memories written before this pass will retrieve poorly until they age out via pruning or get re-ingested.

Also confirm you have internet on first run — `sentence-transformers` will auto-download the BGE model from Hugging Face the first time `VectorStore` is constructed.

## 1. Does it even start

- [ ] `python main.py` — CLI starts with no import errors, no traceback.
- [ ] `python main_gui.py` — GUI opens with no import errors (if you use the GUI).
- [ ] Send one message end-to-end in each and confirm you get a response, not an exception.

## 2. Chat mode (no tools)

- [ ] Ask something that shouldn't trigger a tool: *"how are you"*, *"what's the capital of France"*.
- [ ] Should respond conversationally in plain text — no JSON, no tool chatter.

## 3. The final_answer fix (this was a real bug — worth confirming directly)

- [ ] Ask something that resolves in one search step, e.g. *"search the web for the current version of Python"*.
- [ ] You should get an actual answer, not a generic **"Task failed. Check logs/arbiter.log for details."**
- [ ] Check `logs/arbiter.log` — you should see `Step N | final_answer` in the log, not a `Tool 'final_answer' not found` error.

## 4. Unified loop — write_file / open_application interaction

- [ ] *"Write a short poem to a file on my desktop and open it"* — should **not** open a blank Notepad window; should `write_file` then `open_file` so the content is already there when it opens.
- [ ] *"Open notepad"* (no content mentioned) — should just open the app, nothing written.
- [ ] *"Write a python script that prints hello world and run it"* — should `write_file` then `run_command`/`run_python`, and you should see the actual output.

## 5. run_python sandboxing (the Windows timeout bug fix — important to actually test)

- [ ] Simple case: *"run python code to calculate 17 * 23"* — should return `391` in stdout.
- [ ] **The regression test that matters most:** ask it to run something that hangs, e.g. a snippet with `while True: pass`. Before this pass, this would **hang forever on Windows** (the old timeout was a no-op there). Now it should return an error like *"Execution exceeded 10s timeout"* within roughly `tools.run_python_timeout` seconds (default 10s) — confirm Arbiter stays responsive afterward instead of freezing.
- [ ] Confirm variables the script sets (e.g. `x = 5`) still come back in the result's `locals`.

## 6. Audit trail

- [ ] After a few tasks above, check that `logs/audit.db` exists.
- [ ] Open it (`sqlite3 logs/audit.db "select tool, risk, status from tool_executions order by id desc limit 20;"` or any SQLite browser).
- [ ] Confirm rows exist for tools you ran, and that `write_file`/`run_python`/`run_command` show `risk = destructive` while `search_web` etc. show `normal`.

## 7. Research pipeline (download → ingest → retrieve, plus citations)

- [ ] *"Search arxiv for 'attention is all you need' and download it"* — should download a PDF into `papers/`.
- [ ] *"Ingest papers/1706.03762.pdf into your knowledge base"* (adjust filename) — should return `status: ingested` with a `citations_found` count > 0.
- [ ] *"What do you know about self-attention?"* — should now be able to answer from the ingested paper (via the new `search_knowledge` tool), not just the web.
- [ ] Check `memory_db/arbiter.sqlite3` — `knowledge_entries` and `citations` tables should have rows (`sqlite3 memory_db/arbiter.sqlite3 "select count(*) from citations;"`).

## 8. Content safety on scraped pages

- [ ] *"Read this webpage and summarize it: <any article URL>"* — should still return a normal, readable summary. Output is now wrapped internally in `[BEGIN WEBPAGE...]` / `[END WEBPAGE...]` markers before it reaches the LLM — you shouldn't see these markers leak into the final answer shown to you, only in the raw tool result if you check debug logs.

## 9. Task graph visibility (optional — needs debug mode)

- [ ] Toggle debug mode on (CLI: type `debug on`) and run a multi-step task like the arxiv one above.
- [ ] Check `logs/arbiter.log` for `Task graph: [...]` entries — confirm task statuses move from `pending` → `complete` as each step finishes.

## 10. Memory pruning (only worth testing if you want to see it fire)

- [ ] Temporarily lower `memory.max_entries` and `memory.prune_check_interval` in `config/settings.yaml` (e.g. to 10 and 5) and have several short conversations.
- [ ] Confirm older entries get dropped from the Chroma collection (log line: `Pruned N memory entries...`).
- [ ] Revert the config values afterward — these low numbers are only for testing, not real use.

## 11. Multi-turn continuity

- [ ] Do a task, then in the same session ask *"what was the last thing you did?"* — should reference the prior result naturally (uses `ConversationMemory` + the previous-task context in `handle_chat`).

## 12. Config sanity

- [ ] Confirm `config/settings.yaml` still loads without errors (if step 1 passed, it did).
- [ ] If you rely on `ARBITER__` environment variable overrides, confirm one still works, e.g. `ARBITER__MODELS__DEFAULT_MODEL=llama3:8b`.

## 13. New web GUI (replaces the PyQt6 desktop GUI)

- [ ] `python main_gui.py` -- server starts, browser opens to the Arbiter interface (default http://127.0.0.1:8321). No PyQt6 needed.
- [ ] Send a message that uses tools -- while it works you should see a live activity card ("Running search_web...") with per-step checkmarks, not a frozen spinner.
- [ ] Press the Stop button (or Esc) mid-task -- generation halts between steps and you get a partial answer prefixed "(Stopped early.)".
- [ ] Restart the app -- previous conversations appear in the sidebar, grouped by date. Conversations created in the old PyQt GUI should appear too (same storage).
- [ ] Sidebar: search filters chats; hover a chat for rename/delete; double-click renames; delete asks for confirmation.
- [ ] Edit a user message (hover -> Edit) and resend -- the conversation truncates from that point, both on screen and on disk after a reload.
- [ ] Retry an assistant message -- same truncation behavior, re-asks the preceding user message.
- [ ] Markdown: ask for a response with a code block -- code renders in a block with a working Copy button; links open in a new tab.
- [ ] Theme toggle (sidebar footer) switches light/dark and survives a restart.
- [ ] Debug mode toggle -- responses to tool tasks get an expandable "N steps" trace showing the task graph.
- [ ] Activity log (sidebar footer) -- shows recent tool executions from logs/audit.db; the Destructive filter works.
- [ ] Knowledge & citations (sidebar footer) -- after ingesting a paper (checklist item 7), entries appear; clicking a source shows its extracted citations.
- [ ] While a response is generating, sending in a second tab returns "A response is already being generated." rather than interleaving.

## 14. run_command guard

- [ ] *"run the command `echo hello`"* -- works normally.
- [ ] *"run the command `format c:`"* (or `shutdown /s`) -- comes back blocked with an explanation, agent stays alive, and the attempt appears in the Activity log as an error.
- [ ] Set `tools.run_command_guard: false` in settings.yaml -- guard disabled (restore to `true` after testing).

---

If something breaks, `logs/arbiter.log` and `logs/audit.db` are your first stops — both are more informative now than before this pass. Flag whatever fails and I'll dig into the specific file.
