# Arbiter

A local autonomous agent. It runs on your machine, thinks with a local model
through [Ollama](https://ollama.com), and does real work — searching, reading,
writing files, running code, and researching topics on its own time.

Nothing leaves the machine except the web searches it makes on your behalf.
There is no API key, no cloud inference, and no telemetry.

---

## What it actually does

**Interactive.** Ask it something. It plans, criticises its own plan, checks
each action against a policy engine, executes, and reflects on the result.
Every change it makes to disk is journalled and can be undone.

**Unattended.** Give it a research mission — *"search for papers on EEG-based
emotion recognition for the next 3 hours"* — and it works through it in slices,
survives restarts, and writes you a Word report when the budget runs out. When
you haven't asked for anything it reads links you've dropped in a folder,
re-checks topics you've asked it to watch, and scans for world news.

**It tells you when it's done.** Finished work announces itself in the
interface and in conversation, and asks whether you want it now or later.

---

## Requirements

- Python 3.10+
- [Ollama](https://ollama.com) running locally
- A model. The default is `gpt-oss:20b`; roughly 16 GB of RAM or VRAM.

```bash
ollama pull gpt-oss:20b
```

Smaller machines can point `models.default_model` in `config/settings.yaml` at
something lighter. Be aware that reasoning quality drops off sharply below
~7B — see `MODEL_EVAL.md` for measured numbers rather than guesses.

## Install

```bash
python -m venv arbiter_env
arbiter_env\Scripts\activate        # Windows
source arbiter_env/bin/activate     # macOS / Linux
pip install -r requirements.txt
```

## Run

The web interface — chat, research missions, the news briefing, the change log:

```bash
python main_gui.py
```

Opens `http://127.0.0.1:8321` in your browser. `--port 9000` to move it,
`--no-browser` to just start the server.

Or the CLI:

```bash
python main.py
```

Both accept the same policy flags:

| Flag | Effect |
|---|---|
| *(none)* | Autonomous. Everything permitted, subject to the filesystem jail and command blocklist. |
| `--guarded` | Refuses any change that cannot be undone. |
| `--dry-run` | Executes nothing. Reports what each action *would* do. |
| `--readonly` | Read and network tools only. |
| `--curiosity` | Research topics on its own time while the machine is idle. |

---

## The safety model

Arbiter runs with full autonomy by design — it does not stop to ask permission
before each action. That decision only holds up because the constraints are
enforced deterministically, in code, *before* execution, where the model cannot
argue with them:

- **A static capability map.** Every tool is classified READ / NETWORK / WRITE /
  DESTRUCTIVE / EXECUTE / CONTROL at import time. A tool with no declared
  capability fails the test suite rather than defaulting to permitted.
- **A filesystem jail.** Writes and deletes outside `policy.write_roots` are
  refused in every mode. Traversal is resolved before the check.
- **A transaction journal.** Each change captures its inverse operation, so
  `Changes & undo` in the GUI can roll back a file that was overwritten or
  deleted.
- **OS-level containment** for `run_command` and `run_python`: a Windows Job
  Object or POSIX rlimits capping memory, process count, output size, and
  orphaned children, with a confined working directory and scrubbed
  environment.

What this does **not** contain: a permitted command reaching an absolute path,
or the network. For that, run Arbiter itself inside a container or a
low-privilege account. `PROJECT_REPORT.md` §VIII.4 is explicit about which
claims are verified and which are not.

---

## Background learning

Off by default. Enable with `--curiosity` or `curiosity.enabled: true`.

Work is done in priority order, and the order is a statement about whose time
matters — anything you asked for outranks anything Arbiter chose for itself:

1. An active research mission you started
2. Unread links in `~/Desktop/Arbiter Links`
3. A standing interest that is due for a re-check
4. The scheduled morning briefing
5. A world-monitor beat
6. A knowledge gap of its own choosing

Everything it learns becomes ordinary memory, retrievable in normal
conversation — not a separate exhibit you have to go and look at.

Reports land in `~/Desktop/Arbiter Reports` as Word documents, generated from
the standard library with no third-party dependency. Each one ends with
"Questions this did not answer", because a research report that implies
completeness is worse than one that names its gaps.

---

## Tests

```bash
python tests/run_all.py
```

458 checks across 11 suites, stdlib only, no network required. To run one
suite, pass a substring of its name: `python tests/run_all.py policy`.

There's a pre-commit hook that runs the full sweep:

```bash
git config core.hooksPath .githooks
```

---

## Documentation

| File | What's in it |
|---|---|
| `PROJECT_REPORT.md` | The full build history in the order it happened — architecture, every hardening pass, and all 37 bugs with symptom, root cause, fix and verification. |
| `ROBUSTNESS_PLAN.md` | Forward-looking only. What is still to do, and known residual risk. |
| `MODEL_EVAL.md` | Measured model comparisons and the evaluation harness. |
| `REVIEW_RESPONSE.md` | A point-by-point response to an external critique of the project. |
| `TESTING_CHECKLIST.md` | Manual verification steps for the parts no automated test reaches. |

The report is written to be read by someone who wasn't there. Bugs are recorded
with the symptom quoted verbatim, including the ones that were embarrassing —
a mission that finished and silently threw away its own report, a config
default that never applied, a substring match that made `"effective"` match
inside `"ineffective"`. That history is more useful than a clean narrative.

---

## Layout

```
agent/        reasoning, planning, criticism, reflection, missions, curiosity
core/         policy engine, journal, sandbox, scheduler, notifications
tools/        43 registered tools — filesystem, web, research, system
models/       LLM router and Ollama client
memory/       Chroma vector store + SQLite structured store
interface/    CLI and the zero-dependency web GUI
config/       settings.yaml — every knob, commented
tests/        11 suites, 458 checks
legacy/       retired modules, kept as import-raising stubs
```
