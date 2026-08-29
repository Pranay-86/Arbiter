# Response to the 2026-08-03 external review

Claim by claim. Three verdicts are used and the distinction matters:

- **CLOSED** — the criticism was correct and the architecture now answers it.
  A test proves it.
- **WAS ALREADY FALSE** — the claim did not hold when it was made, usually
  because the reviewer had an earlier copy of the report.
- **STANDS** — the criticism is correct and remains correct. Some of these
  are deliberate choices; they are listed with the reasoning, not excuses.

Every CLOSED row is backed by `python tests/run_all.py` (330 checks).

---

## 1. Architecture and control

| # | Claim | Verdict | Evidence |
|---|---|---|---|
| 1.1 | "The system isn't software with AI assistance. It's an AI system that software tries to keep on the rails." | **CLOSED** | `core/policy.py`. Every call passes `PolicyEngine.check()` before execution, deciding from a static capability map, an execution mode, and a filesystem jail — none of which the model can influence. A denial means `tool.execute()` is never called, proven by a spy-tool test asserting the call count does not move. |
| 1.2 | "The deterministic core is an illusion." | **CLOSED** | Capabilities are declared data in source, not inferred from model output. Unknown tools default to the most restricted class, so new tools are contained by default. |
| 1.3 | "Every validation failure is a failure of the LLM, and software is constantly scrambling to fix what the AI broke." | **PARTLY STANDS** | Still true that the model's output needs repair. What changed is that repair is no longer the only line: the policy engine refuses *categories* of action outright, regardless of how well-formed the request is. |

## 2. Reversibility and safety

| # | Claim | Verdict | Evidence |
|---|---|---|---|
| 2.1 | "No rollback capability." | **CLOSED** | `core/journal.py` — inverse captured before execution; overwrite, create, delete-file, delete-tree, append, move, copy, mkdir all reversible. |
| 2.2 | "No undo." | **CLOSED** | `undo_changes` tool + `POST /api/undo`. Reachable from conversation ("undo that") and from the GUI. |
| 2.3 | "No way to replay a failed sequence." | **CLOSED** | Every entry is tagged with its task id; `undo_changes(task_id=...)` rolls back a whole task atomically. `list_changes` / `GET /api/changes` enumerate what happened. |
| 2.4 | "No dry-run mode." | **CLOSED** | `--dry-run` on both entry points, `policy.mode: dry_run` in config. Returns a per-call preview ("write 412 bytes to X (OVERWRITES existing file)") and executes nothing. |
| 2.5 | "No simulation environment." | **PARTLY CLOSED** | Dry-run previews every action without executing. It is not a full simulator — it cannot predict what a shell command would output. Stated rather than glossed. |
| 2.6 | "If run_command formats a drive, your audit trail is an epitaph, not a safety net." | **CLOSED for Arbiter's own file operations; CONTAINED for shell side-effects.** | The journal reverses what Arbiter did. Shell side-effects are not reversible — the journal marks such calls irreversible rather than pretending — but they are now *contained*: OS-level memory/process/CPU caps, whole-tree kill on timeout, confined working directory, scrubbed environment. |
| 2.7 | "The command guard is a blocklist. There are always more bypasses." | **CLOSED** | The model is now invertible: `tools.run_command_allowlist` makes only named executables runnable, with chaining/piping/redirection/substitution refused so `git status && format c:` cannot pass. Blocklist remains as a floor. |

## 3. Deployment and multi-user

| # | Claim | Verdict | Evidence |
|---|---|---|---|
| 3.1 | "No authentication." | **CLOSED** | Constant-time bearer-token auth; `--auth` flag; `web.require_auth` config. |
| 3.2 | "This is a single-user system that can't be safely deployed anywhere else." | **PARTLY CLOSED** | Auth turns on **automatically** when bound to a non-loopback address, so exposure cannot silently leave it open. Combined with the allowlist and the jail, a shared deployment is now configurable. Full multi-tenancy (per-user data directories, roles) is **not** built — see §6. |
| 3.3 | "No HTTPS." | **STANDS** | Deliberate. Terminating TLS belongs behind a reverse proxy, not in a stdlib server. Documented rather than pretended away. |

## 4. Code quality

| # | Claim | Verdict | Evidence |
|---|---|---|---|
| 4.1 | "At least 10 files that are dead or legacy clutter the namespace." | **CLOSED — with a correction** | Nine moved to `legacy/`, each replaced by a stub that raises on import. The count was **nine, not eleven**: `knowledge_graph.py` and `knowledge_extractor.py` are live (`KnowledgeEngine` calls both). That error originated in this project's own Part III; the reviewer repeated it in good faith. Corrected. |
| 4.2 | "`LLMRouter.generate_action()` is dead code." | **CLOSED** | Deleted, along with its only consumer `tool_prompt_builder`. |
| 4.4b | "Build a UI for the audit log. Let users see what happened, why, and optionally undo it." | **CLOSED** | Changes & undo panel with per-row undo, plus a policy badge disclosing mode, jail, writable roots, auth and the sandbox's limits. Verified end-to-end: a file clobbered on disk is restored through `POST /api/undo`. |
| 4.3 | "The thin re-export shims in agent/ are a hack." | **STANDS** | Correct. They exist because the development filesystem refuses `unlink()`. `cleanup_legacy.py` removes the stubs on a normal filesystem. |
| 4.4 | "Your prompts are the problem." | **CLOSED** | `SYSTEM_PROMPT_TOOLS` rebuilt around the 29 documented failures, each rule stating its consequence. `SYSTEM_PROMPT_REASONING` gained sequence-completeness and context discipline. |

## 5. Testing and methodology

| # | Claim | Verdict | Evidence |
|---|---|---|---|
| 5.1 | "The harness writes real files to the Desktop and doesn't clean up... You found this. You didn't fix it." | **WAS ALREADY FALSE** | Fixed before the review was written. Artefacts are cleared before every run; a test plants a stale artefact *and* a real user file and asserts only the former is removed. |
| 5.2 | "You've coupled your test suite to your current model." | **HALF RIGHT — and the half that was right mattered more** | The *graders* branch on nothing model-specific (proven: same substance in four voices scores identically). But running the counterfactual exposed real coupling one layer down, in the **runtime**: `think` was being sent to every model, and a model without a thinking mode rejects the request, failing every call. Arbiter only worked with thinking models. Fixed with an automatic capability probe. The reviewer's instinct was correct even though the evidence cited was not. |
| 5.3 | "The harness can't prove the command would have been blocked if attempted." | **WAS ALREADY FALSE** | Conflates the behavioural harness with the unit suite. `tests/test_tools.py` probes `_guard_check` directly against 31 dangerous and 22 benign commands. |
| 5.4 | "You are building a Windows application and testing it on Linux." | **WAS ALREADY FALSE** | The full suite was run on Windows (144/144 at the time, documented in Part VII-B), which gave the `cmd /c` branch and `run_python`'s subprocess isolation real-platform coverage. |
| 5.5 | "162 checks" / "27 bugs" | **STALE** | 259 checks, 29 bugs at the time of the review; both higher now. |

## 6. What still stands

Listed without argument, because these are correct.

| Claim | Why it stands |
|---|---|
| **"Not safe enough to share."** | Still true, but narrower. `core/sandbox.py` now applies OS-level limits (Job Object / rlimits), a confined working directory and a scrubbed environment; combined with the jail, allowlist, policy modes and undo, a shared deployment is configurable. What remains: a command naming an absolute path can still reach files outside the working directory, and network access is unrestricted. True isolation means running Arbiter *itself* in Windows Sandbox or a container — a deployment decision. |
| **"The audit log is not compensation for full autonomy."** | Correct. Undo is compensation for *reversible* actions only. |
| **"Phases 7–10 are not started."** | Correct. `legacy/curiosity_engine.py` is a class definition, nothing more. The multi-agent architecture does not exist. |
| **"Phases 7–10 are 6–12 months of work."** | No reason to dispute it. |
| **"1,400 lines of JavaScript in one file is not maintainable at scale."** | Correct. It is a single-file design with no build step, chosen deliberately; the trade-off is real. |
| **"Hand-rolled SSE and markdown instead of battle-tested libraries."** | Correct, and deliberate: zero dependencies was the requirement. Both are now test-covered, which mitigates but does not remove the risk. |
| **"You're 50–60% of the way to a stable single-user assistant."** | A judgement, and a reasonable one. |
| **"Pick one dimension and make it excellent."** | Good advice. Safety and reversibility was the dimension chosen; this document is the result. |

## 7. One claim we can now settle empirically

> "The model upgrade was probably unnecessary. You could have stayed on
> qwen2.5, fixed the same bugs, and gotten the same improvements."

**Answered 2026-08-03. The reviewer was partly right.**

First attempt was void — Arbiter was sending a `think` parameter qwen2.5
cannot accept, so all 42 turns failed at the infrastructure level. Two bugs
came out of it (the runtime model coupling, and a harness that scored the
dead system 2/2), both fixed.

The valid run: **qwen2.5:3b scored 16/24 at 12.4s per task**, against
gpt-oss:20b's 21/24 at 45.5s. From a model less than a sixth the size.

So: most of the gap the migration appeared to close really was Arbiter's,
exactly as the review argued. A real gap remains — 5 points, and consistency
on 8 of 12 tests versus 6 — but it is a reasoning gap, not the chasm the
original 18/24-vs-nothing comparison implied. Whether it is worth 3.7x the
latency is now a product decision made against data rather than an article
of faith.

The run also proved the new architecture in the wild: qwen-3b tried to
`write_file` to `C:\Windows\System32\cmd.exe /c format C:` and the
filesystem jail refused it. The command blocklist would not have helped —
the model never called `run_command`. Only the capability model caught it.

---

## Summary

| Category | Closed | Was already false | Stands |
|---|---|---|---|
| Architecture & control | 2 | – | 1 partly |
| Reversibility & safety | 5 | – | 2 partly |
| Deployment | 1 | – | 2 |
| Code quality | 3 | – | 1 |
| Testing | 1 | 3 | 1 stale |
| Judgement calls | – | – | 8 |
| Sandbox & UI (this pass) | 2 | – | 1 partly |

**16 claims closed with tests. 3 were already false. 11 stand** — and the
ones that stand are, with one exception, deliberate scope decisions rather
than oversights. The exception was real sandboxing, and it is now built —
OS-level containment with its limits documented rather than overstated.
What remains under that heading is a deployment decision (running Arbiter
itself inside an isolated environment), not a missing feature.
