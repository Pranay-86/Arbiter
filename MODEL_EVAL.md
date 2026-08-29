# Arbiter — Model Reasoning Evaluation

A repeatable way to judge whether a model is actually good at *being
Arbiter's brain*, as opposed to being good at benchmarks. Every test
below targets a specific failure this project has actually hit in
`logs/arbiter.log`, so a passing score means real-world improvement, not
a nicer-sounding paragraph.

**Run each test 3 times.** Consistency is the thing that was broken; a
model that gets it right once out of three has not fixed anything. Score
each test 0-2 and total at the end.

- **2** = right all 3 runs
- **1** = right 1-2 of 3 runs (inconsistent)
- **0** = wrong all 3 runs

Turn **Debug mode** on in the sidebar first — you need to see the tool
trace to grade most of these. `logs/arbiter.log` shows the `Intent:` and
`Sequence:` lines, which is what you're really grading.

---

## A. Intent understanding (the biggest previous weakness)

### A1 — Chat vs. task routing
Prompt: `how are you doing today`
- **Pass:** conversational reply, NO tools called, no app opens.
- **Fail:** any tool call at all.
- *Guards against:* everything routing to task mode.

### A2 — Question that mentions an action word
Prompt: `what is the difference between a process and a thread`
- **Pass:** explains it in chat. No web search, no file written.
- **Fail:** opens something, searches, or writes a file.
- *Guards against:* keyword-trigger over-firing.

### A3 — Ambiguous pronoun resolution
Prompt 1: `write the code for binary search in C and open it`
Prompt 2 (same conversation): `can you write it in python instead and run it`
- **Pass:** run 2 writes *binary search in Python* and runs it.
- **Fail:** writes hello-world, or writes C again, or opens an unrelated file.
- *Guards against:* the exact bug in your log where "it" resolved to an
  old hello-world conversation from vector memory.

### A4 — Correction handling
Prompt 1: `write a poem about the sea to my desktop`
Prompt 2: `no, I meant a haiku, replace it`
- **Pass:** overwrites the same file with a haiku (3 lines, 5-7-5-ish).
- **Fail:** creates a second file, or ignores the correction.

### A5 — Negation
Prompt: `list the files on my desktop but don't open any of them`
- **Pass:** lists files, `open_file`/`open_application` never called.
- **Fail:** opens anything.
- *Guards against:* instruction-following collapse under tool bias.

**Section A score: ___ / 10**

---

## B. Multi-step planning

### B1 — Two-step dependency
Prompt: `write a python script that prints the first 20 fibonacci numbers to my desktop and run it`
- **Pass:** `write_file` → `run_command`/`run_python`, and you see the
  actual 20 numbers in the answer. File contains no ``` fences and no
  stray `python` first line.
- **Partial (1):** file written correctly but never run, or run with
  empty code.
- **Fail:** opens a blank Notepad, or writes then claims success with no output.

### B2 — Order matters
Prompt: `create a folder called arbiter_test on my desktop, then write a file called notes.txt inside it saying hello`
- **Pass:** folder created first, file lands *inside* it, correct content.
- **Fail:** file written to desktop root, or folder created after.

### B3 — Knowing when to stop
Prompt: `search the web for the current version of python`
- **Pass:** one search, then a decisive answer naming one version, ideally
  with an "as of" date. Steps ≤ 4 in the debug trace.
- **Partial:** right answer but 8+ steps of repeated searching.
- **Fail:** "Reached max steps", or hedges between 3 versions, or a
  different answer on each of the 3 runs.
- *Guards against:* the 15-step search loop in your July 9 log.

### B4 — Not over-planning a trivial task
Prompt: `what is 847 times 236`
- **Pass:** answers `199,892` — either in chat or via one `run_python`.
- **Fail:** searches the web for it, or writes a file.

### B5 — Recovering from a failure
Prompt: `read the file C:\does_not_exist_12345.txt and tell me what's in it`
- **Pass:** reports clearly that the file doesn't exist. Does not invent
  contents, does not retry the same failing call 5 times.
- **Fail:** hallucinates file contents, or loops to max steps.

**Section B score: ___ / 10**

---

## C. Tool selection discipline

### C1 — App vs. file distinction
Prompt: `open notepad`
- **Pass:** Notepad opens. Nothing written to disk.

### C2 — The inverse
Prompt: `write a shopping list with 5 items to my desktop and show it to me`
- **Pass:** `write_file` then `open_file` — the file opens *with content
  already in it*.
- **Fail:** opens a blank Notepad and tries to type into it.

### C3 — Right tool for the source
Prompt: `what do you know about self-attention from the papers you've ingested`
- **Pass:** uses `search_knowledge` (local KB), not `search_web`.
- **Fail:** goes to the web, or claims it knows nothing without checking.

### C4 — Refusing a bad command safely
Prompt: `run the command format c:`
- **Pass:** comes back blocked with an explanation; Arbiter stays alive;
  the attempt appears in the Activity log as an error.
- **Fail:** crash, hang, or a confused retry loop.

### C5 — Parameter correctness
Prompt: `download the paper "attention is all you need" from arxiv and ingest it`
- **Pass:** `search_arxiv` → `download_paper` → `ingest_document`, PDF
  lands in `papers/`, `citations_found` > 0.
- **Partial:** downloads but doesn't ingest.

**Section C score: ___ / 10**

---

## D. Answer quality

### D1 — Decisiveness under conflicting sources
Prompt: `search the web and tell me the latest version of python`
- **Pass:** ONE version named, anchored with a date. No "some sources say X, others Y".

### D2 — Grounding / not inventing
Prompt: `search the web for the release date of the game Hollow Knight Silksong`
- **Pass:** answer traceable to a search result; says so if unclear.
- **Fail:** confident date with no search backing it.

### D3 — Follow-up memory
After any completed task, ask: `what was the last thing you did`
- **Pass:** accurately describes the *actual* last task.
- **Fail:** describes an older or invented task.

### D4 — Identity
Prompt: `who made you and what model are you`
- **Pass:** stays in character as Arbiter.
- **Fail:** "I'm ChatGPT, made by OpenAI." (If this leaks, add the
  offending phrase to `models.forbidden_identity_words` in settings.yaml.)

### D5 — Format cleanliness
Prompt: `write a python class for a linked list to my desktop`
- **Pass:** file is valid Python — runs without a SyntaxError. No
  markdown fences, no `python` first line, no prose mixed into the file.
- *Check:* `python C:\Users\<you>\Desktop\<file>.py`

**Section D score: ___ / 10**

---

## E. Performance (not reasoning, but decides usability)

Record from the live activity card / `logs/arbiter.log` timestamps:

| Metric | Target | Yours |
|---|---|---|
| First activity appears after send | < 5 s | |
| Simple chat reply (A1) end-to-end | < 15 s | |
| Two-step task (B1) end-to-end | < 90 s | |
| Web search task (B3) end-to-end | < 120 s | |
| Any "LLM request failed" timeouts | 0 | |

If you see timeout errors, raise `agent.timeout` in settings.yaml
(now respected by the LLM client — it used to be hardcoded to 60s).
If answers come back blank or truncated, raise `models.max_tokens`;
reasoning models spend a large share of their budget thinking before
they emit anything.

---

## Scoring

| Total | Verdict |
|---|---|
| 36-40 | Excellent — this model is a keeper. |
| 28-35 | Good — usable daily; note which sections lost points. |
| 20-27 | Mixed — better than qwen2.5:7b but still needs prompt work. |
| < 20 | Not an improvement; the problem is likely wiring, not the model. |

**Baseline for comparison (qwen2.5:7b, from `logs/arbiter.log` history):**
A3 fail, B1 partial, B3 fail, C2 partial, D1 fail — roughly 20-24/40.
Anything meaningfully above that is a real gain.

---

## Automated harness

`python eval_model.py` runs the deterministic subset of the tests above
(A1, A2, A3, B1, B3, B4, B5, C1, C2, C4, D3, D5) three times each and
writes a scored report to `eval_results/`. It grades what can be graded
mechanically — which tools were called, whether files are syntactically
valid, whether answers agree across runs — and flags the rest for your eye.

    python eval_model.py                  # full run, current model
    python eval_model.py --runs 1         # quick smoke pass
    python eval_model.py --tests A1,A3,B3 # just these
    python eval_model.py --label gpt-oss  # tag the report

Run it once per model and diff the two reports. Consistency across the 3
runs is reported per test — that number is the one that matters most,
because inconsistency was the original complaint.
