# Arbiter — Robustness Plan

**Forward-looking plan only.** What has already happened — the design
origin, build history, as-built architecture, every hardening pass and
every bug fixed — is recorded in **`PROJECT_REPORT.md`**. This file is
deliberately kept short so it stays current: it is the list of what is
still to do.

Last reviewed: 2026-08-04 (after the completion-handshake work; see
`PROJECT_REPORT.md` Part IX-C).

---

## 1. Open items, by priority

### P1 — Do next

| # | Item | Why it matters |
|---|---|---|
| 1.1 | ~~Commit the test suites.~~ **DONE 2026-08-03, extended 2026-08-04** — 458 checks across 11 suites in `tests/`, run with `python tests/run_all.py`. | The sandbox reset destroyed the `/tmp` copies before this was done; the suites had to be rebuilt. The risk was real. |
| 1.2 | **Re-run the evaluation** after the round-7/8 fixes (double-escape, literal-`\n` repair, A3 grader, run isolation, follow-up memory suppression). | Round 7 scored 21/24. A3 and B1 are the two tests still inconsistent; both now have targeted fixes. |
| 1.4 | ~~Isolate eval runs from each other.~~ **DONE 2026-08-03** — known artefacts cleared before every run; `--no-clean` opts out. | Consistency scores are now measuring the agent rather than leftover disk state. |
| 1.5 | ~~A3 memory hijack.~~ **DONE 2026-08-03** — semantic memory is now withheld entirely on follow-up messages, not merely labelled. | Labelling asked the model to make the right choice; withholding removes the wrong one. Verify in the next eval. |
| 1.6 | ~~OS-level sandbox for `run_command`.~~ **DONE 2026-08-03** — `core/sandbox.py`: Windows Job Object / POSIX rlimits, confined cwd, scrubbed environment. | Contains CPU, memory, process count, output size, orphaned descendants and credential inheritance. Does **not** contain absolute-path file access or network — see 2.9. |
| 1.7 | **Human verification of the notification banner and Watching panel.** Start a short mission, press **Finish now**, confirm the notice appears with the report path and that **Later** keeps it. | The one part of Part IX-C with no automated coverage — the JS itself is untested; the endpoints beneath it are covered end to end. |
| 1.3 | **Human verification of the web GUI.** No browser exists in the dev sandbox. | Visual/interaction layer is the one substantial piece of the 2026-08-01 work with no verification at all. `MODEL_EVAL.md` §13 is the checklist. |

### P2 — Should do

| # | Item | Notes |
|---|---|---|
| 2.1 | Delete bug artefacts: the literal `%USERPROFILE%/` directory and the malformed `bfs.py` in the project root. | Harmless but confusing; see `PROJECT_REPORT.md` §VIII.5. |
| 2.7 | Run `python cleanup_legacy.py` on Windows to delete the retired stubs. | The dev filesystem refuses `unlink()`; stubs raise on import meanwhile, so nothing can depend on them. |
| 2.2 | ~~Verify `%VAR%` expansion on real Windows.~~ **DONE 2026-08-03** — covered by the 144/144 Windows run of `tests/run_all.py`. | Also gave the `run_command` cmd branch and `run_python` subprocess isolation real-platform coverage. |
| 2.3 | ~~Fix `_enforce_identity()`'s blind global replace.~~ **DONE 2026-08-03** — matches identity claims only ("I am X", "my name is X"), never bare vocabulary. | Prose and code about OpenAI/Llama/Qwen now survive byte-for-byte. |
| 2.8 | ~~Model counterfactual.~~ **DONE 2026-08-03** — qwen2.5:3b scored 16/24 at 12.4s/task vs gpt-oss:20b 21/24 at 45.5s. | Most of the migration's apparent gain was Arbiter's own bugs, as the review argued. A 5-point reasoning gap remains. Worth re-running with qwen2.5:7b for a like-for-like size comparison. |
| 2.4 | ~~Decide the fate of inert modules.~~ **DONE 2026-08-03** — nine moved to `legacy/` with import-raising stubs; `generate_action`/`tool_prompt_builder` deleted. | Old note: | `emotion_engine`, `expert_router`/`CuriosityEngine`, `goal_generator`, `query_rewriter`, `scheduler`, `knowledge_graph`, `knowledge_extractor`, `tool_prompt_builder` + `LLMRouter.generate_action()`. Either wire them in or remove them; leaving them is the "half-wired feature" pattern the hardening passes cleaned up. |
| 2.5 | Re-run `TESTING_CHECKLIST.md` end to end against gpt-oss:20b. | It was written for the qwen-era system. |
| 2.6 | ~~Wire `tests/run_all.py` into a git pre-commit hook.~~ **DONE 2026-08-03** — `.githooks/pre-commit`; install with `git config core.hooksPath .githooks`. | |
| 2.9 | Decide whether to run Arbiter itself inside Windows Sandbox / a container / a low-privilege account. | The remaining half of the isolation story. `core/sandbox.py` constrains the *child*; only this constrains what an allowed command can reach. A deployment decision, not a code change. |

### P3 — Watch

| # | Item | Trigger to act |
|---|---|---|
| 3.1 | Ollama 500 errors (seen twice, eval round 1) | If they recur, investigate VRAM pressure. |
| 3.2 | arXiv 429 rate limiting (seen once, caused by the fallback bug) | Should be gone now that fallback no longer calls arXiv for unrelated tasks. If it returns, add backoff. |
| 3.4 | Evaluate against a second model periodically. | Bug #33 (a crash on a common path) survived seven gpt-oss rounds and was found immediately by a weaker model making different tool choices. One model exercises one slice of the code. |
| 3.3 | Task-graph early completion | Deliberate trade-off: if the Reasoner undercounts steps, the graph completes early. Fix by making sequence planning more conservative, *not* by reverting the authoritative-graph behaviour. |

---

## 2. Known residual risk

- **A permitted command can still reach absolute paths and the network.**
  `core/sandbox.py` now constrains the child process — CPU, memory, process
  count, output size, whole-tree kill on timeout, confined working
  directory, scrubbed environment — and the blocklist, allowlist and
  filesystem jail sit in front of it. What none of that stops is an allowed
  command naming `C:\Users\me\important.docx` outright, or making a
  network request. Closing that means isolating Arbiter *itself* (Windows
  Sandbox, container, or a low-privilege account), which is a deployment
  decision rather than a code change — tracked as P2.9.
- **Undo covers Arbiter's file operations, not shell side-effects.** The
  journal reverses what Arbiter did; it cannot reverse what a command did.
  Such calls are recorded as irreversible rather than silently appearing
  undoable.
- **Fixes must be tested against correct input as well as broken input.**
  Bug #11's repair was verified only against malformed JSON, so it silently
  corrupted well-formed JSON for weeks (#26). When fixing a parser, assert
  that valid input round-trips unchanged.
- **Guard corpora must be written around threats, not implementations.**
  The `format` gap survived every prior test run because the tests used the
  same naive command form the pattern was built around. When adding a
  pattern, add the variants an attacker or a confused model would actually
  produce.
- **No confirmation gate on destructive tools.** A standing owner decision,
  not an oversight. The compensating controls are the audit trail and the
  command guard. Recorded here so the trade-off stays visible.
- **Prompt-injection defence is one layer deep.** `content_safety.py`
  strips known injection patterns from scraped pages and wraps them in
  untrusted-data markers. That is a real first layer, not a guarantee.
- **Single-user, no auth.** The web interface binds `127.0.0.1` with no
  authentication. Do not expose it without adding one.

---

## 3. Roadmap: unbuilt phases

From the original design document. Deliberately deferred — the phase
ordering puts them after the Phase 0–6 foundation, and building them
earlier would repeat the half-wired-feature pattern that the hardening
passes existed to clean up.

| Phase | Objective | Prerequisite |
|---|---|---|
| ~~7 — Curiosity Engine~~ | **BUILT 2026-08-03.** Rewritten scheduler, gap-driven topic selection, budgeted research pipeline, GUI panel. Off by default; `--curiosity` to enable. | — |
| 8 — Cognitive Brain | Multi-agent: executive controller routing to Planner / Knowledge / Curiosity engines plus domain experts | Phase 7; also a decision on whether one local model can carry multiple specialised roles |
| 9 — Ethics Layer | Empathy / harm-prevention / fairness / responsibility modules evaluating proposed actions | Phase 8's controller |
| 10 — Autonomous Research Mode | Long-horizon unattended research ("research RL for 6 hours") | Phase 7 is done, so this is now mostly longer budgets plus a report-generation stage — a smaller step than the numbering suggests |

A pragmatic note on Phase 8: the design assumes multiple specialised
agents. On a single local 20B model, "multi-agent" means multiple prompted
roles sharing one model, and each role costs a full inference round-trip.
The current loop already makes 3–5 LLM calls per task at ~40s per task.
Measure before committing to that architecture.

---

## 4. Model tuning levers

If output quality is short, in order of cost:

1. `models.reasoning_effort: "medium"` — better planning, slower.
2. `models.max_tokens` higher — if answers truncate.
3. `qwen3:30b-a3b` — rated highest for agent-loop consistency in published
   tests; needs ~18–20 GB.

---

## 4b. Phase 7 follow-ups

| # | Item | Notes |
|---|---|---|
| 4.1 | Run a real 2–3h mission and read the report. | Everything is tested against a fake search backend; only a real run shows whether the synthesis is worth reading. |
| 4.2 | Put 5–10 links in `~/Desktop/Arbiter Links` and check the Word output. | Tests confirm the documents are valid and distinct; only you can judge whether the extract is worth keeping. |
| 4.4 | Tune the beats in `learning.beats` to what you actually follow. | The eight defaults are a starting point. Add your industry, your region, specific companies. |
| 4.5 | Let the briefing run a week, then judge signal vs noise. | Deduplication is the thing most likely to need tuning. |
| 4.3 | Watch the journal after the first unattended nights. | Curiosity runs with full autonomy by design; the journal is what makes that recoverable. Confirm it is capturing what you would want to undo. |

## 4c. Follow-ups from the completion-handshake work (2026-08-04)

| # | Item | Notes |
|---|---|---|
| 4.6 | Run a mission to completion and read the "Questions this did not answer" section. | Generated from findings by `researcher.open_questions()`. Only a real report shows whether the questions are worth asking. |
| 4.7 | Add 2–3 standing interests and let them rotate for a week. | `learning.interest_interval_minutes` defaults to 6 hours. The thing to judge is whether "something changed" fires often enough to be useful and rarely enough to be trusted. |
| 4.8 | Turn on `learning.digest_enabled` and set `digest_at`. | Off by default. Once-per-day is enforced by `is_due()`; confirm a restart mid-morning does not produce a second copy. |
| 4.9 | Watch contradiction detection for false positives. | The heuristic now ranks rather than filters, so the model sees more candidates and will occasionally be asked about pairs that merely sound opposed. If the notices get noisy, tighten `related()` before tightening `_looks_opposed` — the ordering of those two is deliberate. |
| 4.10 | Audit remaining `cfg.get(key, "")` call sites. | Bug 37: `cfg.get` defaults only on an *absent* key, and the shipped config sets these to `""`. The learning paths are fixed; other subsystems were not swept. |

## 5. Process

**Document as you go.** Every change, discovery, or fix is written into
`PROJECT_REPORT.md` immediately after it is resolved — symptom (quoted
verbatim), root cause (confirmed by reproduction), fix (with reasoning for
the approach chosen), verification (including what remains unverified).
This plan file gets updated at the same time: items move out of it as they
are completed, and new items land here as they are discovered.

The 2026-08-01 session had to be reconstructed retroactively from chat
history and diffs. That is the failure mode this rule prevents.
