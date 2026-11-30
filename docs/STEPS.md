# FORGE — Step-by-Step Guide (study notes)

A plain-English record of what each step built, how it works, and how to check it yourself.
Read this before the viva. Each step ends with likely examiner questions and short answers.

| Step | Covers | Checkpoint in brief | Status |
|---|---|---|---|
| 1 | Design docs + project skeleton | CP1 — Design & threat model | ✅ Done |
| 2 | Agent loop, tools, permissions, plan mode (FR-01 → FR-05) | CP2 | ✅ Done |
| 3 | Subagents, worktrees, context, memory, checkpoints (FR-06 → FR-10) | CP3 | ⏳ Next |
| 4 | Hooks, MCP, self-verify, headless/CI, model routing (FR-11 → FR-15) + security | CP4 | ⬜ |
| 5 | Tests/coverage, benchmarks, report, demo video | Final | ⬜ |

---

## The big picture (read this first)

FORGE is a program you run inside a code project. You type a goal ("fix the failing test"),
and it works like a junior developer:

```
 you type a goal
      │
      ▼
 ┌─────────────┐   "what should I do next?"   ┌───────────┐
 │ Agent loop  │ ───────────────────────────▶ │ LLM model │
 │ (our code)  │ ◀─────────────────────────── │ (Claude / │
 └─────────────┘   "call Read on app.py"      │  GPT)     │
      │                                       └───────────┘
      ▼
 ┌─────────────┐  is this allowed?  ┌────────────────┐
 │ Tool runtime│ ─────────────────▶ │ Policy engine  │
 └─────────────┘ ◀───────────────── └────────────────┘
      │  yes → run the tool (read file, edit, run command…)
      ▼
 result goes back to the model → repeat until the model says "done"
```

The model never touches your files directly. It can only *ask* for a tool, and every request
passes through the same checks. That single "chokepoint" is the main safety idea of FORGE.

The brief asks for **8 layers**. Each one is a folder in `src/forge/`:

| Folder | Layer | In one sentence |
|---|---|---|
| `interface/` | L1 | How you talk to FORGE (terminal screen, or `-p` for scripts) |
| `orchestrator/` | L2 | The brain: the loop, plan mode, later the subagents |
| `tools/` | L3 | The things FORGE can do (Read, Edit, Bash…) |
| `policy/` | L4 | Decides allow / ask / deny for every action |
| `context/` | L5 | Keeps the conversation small enough for the model (Step 3) |
| `memory/` | L6 | FORGE.md notes + code search index (Step 3) |
| `sandbox/` | L7 | Where commands actually run (the shell) |
| `state/` | L8 | Saving progress, undo, cost tracking (Step 3/4) |
| `llm/` | helper | Talks to Anthropic / OpenAI |

Each folder has an `interface.py` that says **what** the layer must do. The other files say
**how**. This is why each layer can be tested on its own.

---

## Step 1 — Design & skeleton

**Goal:** decide the design before writing code, as Checkpoint 1 asks.

**What was made**
- `docs/architecture.md`: the 8 layers, how one turn works, and a table linking every FR to a file.
- `docs/adr/0001`–`0008`: 8 Architecture Decision Records (the brief needs 6+). Each one is
  "we had this problem → we chose this → here's the trade-off".
- `docs/threat-model.md`: STRIDE table of what could go wrong (secrets leaking, force-push,
  sandbox escape…) and how we stop each one.
- `pyproject.toml` (dependencies, managed by `uv`) and the folder for each layer.
- `.forge/agents/*.md`: the 6 required subagents (used in Step 3).

**Most important ADR:** ADR-002. The brief says the loop, edit engine, permission engine and
compactor must be *our own code*, and any code that skips CrewAI must be justified. ADR-002 is
that justification: CrewAI can't do parallel tool calls, stale-write checks, a permission check
before every tool, or Esc cancel, so we use CrewAI only to decide *which agent runs when*.

**Viva questions**
- *Why 8 separate layers?* So each can be tested and replaced alone; the brief requires it.
- *What is an ADR?* A short record of one design decision, the options, and why we chose one.
- *What is STRIDE?* Spoofing, Tampering, Repudiation, Information disclosure, Denial of
  service, Elevation of privilege: a checklist for finding security threats.

---

## Step 2 — Agent loop, tools, permissions, plan mode (FR-01 → FR-05)

### FR-01 · The agent loop — `orchestrator/loop.py`

**What:** the cycle *ask model → run tools → give results back → repeat*.

**How, step by step** (`AgentLoop.run`):
1. Add your message to `history`.
2. Check limits: too many turns? too many tokens? over the dollar budget? → stop.
3. Stream the model's reply. Text is shown live; tool requests are collected.
4. No tool requests → finished.
5. Otherwise send all tool requests to the **ToolRuntime**, add the results to history, go to 2.

**Parallel calls:** if the model asks for several *read-only* tools at once (e.g. 4 × Read),
they run together with `asyncio.gather`. Anything that changes files runs one at a time, in order.
See `ToolRuntime._batches` in `tools/runtime.py`.

**Budget cap:** before each turn we check *spent so far + cost of last turn > cap*. So we stop
*before* going over, not after. Prices are in `llm/prices.py`; an unknown model is charged at
the most expensive price, so the cap is never too generous.

**Esc (interrupt):** `interface/keys.py` watches the keyboard in a background thread.
Pressing Esc sets an `asyncio.Event`:
- *while the model is typing* → the stream is cancelled; any half-finished tool requests are
  thrown away; the text you already saw is kept.
- *while a tool runs* → Bash gets Ctrl+C (SIGINT); other tools are cancelled. Every tool
  request still gets an answer ("INTERRUPTED"), so the history stays valid and you can carry on.
- *files are never half-written* because `atomic_write` (in `tools/fsutil.py`) writes a temp
  file and then renames it in one step, and contains no `await`, so cancel can't happen mid-write.

### FR-02 · The tools — `tools/`

| Tool | File | Notes |
|---|---|---|
| Read | `file_tools.py` | line numbers, `offset`/`limit`, images, notebooks |
| Write | `file_tools.py` | new file, or full replace (must Read first) |
| Edit | `file_tools.py` | exact text replace; **refuses if the text matches 0 or 2+ places** |
| MultiEdit | `file_tools.py` | several edits, all-or-nothing |
| LS, Glob, Grep | `file_tools.py`, `search_tools.py` | Grep uses ripgrep, Python fallback if missing |
| Bash, BashOutput, KillShell | `shell_tools.py` + `sandbox/shell.py` | one shell that remembers `cd` and `export` |
| WebFetch | `misc_tools.py` | only hosts on the allowlist, checked on every redirect |
| TodoWrite | `misc_tools.py` | the live to-do list |
| ExitPlanMode | `misc_tools.py` | hands the plan to you for approval |

Every tool has a **JSON Schema** (what inputs it accepts). Bad input never reaches the tool;
the runtime returns `INVALID_INPUT`. Every failure is a **structured error**:
`{code, message, hint}`. The `hint` tells the model what to do next, e.g. *"Call Read first"*.

**How the persistent shell works** (`sandbox/shell.py`): one bash process stays open all session.
For each command we send it base64-encoded and run it with `eval` (so quotes can't break
anything), then print a secret "done" marker with the exit code and folder. We read output
until we see the marker. After every command we save exported variables to a file, so if the
shell ever has to be restarted (timeout, Esc on Windows) we restore the folder and variables.
On Windows this uses Git Bash.

### FR-03 · Stale-write protection — `tools/read_tracker.py`

When FORGE reads a file it stores the file's **SHA-256 hash**. Before any Edit/Write:
- file never read → refuse with `NOT_READ` ("Read it first");
- file's hash changed since the read (you edited it meanwhile) → refuse with `STALE_FILE`
  ("Read it again, then redo the change").

We use a hash, not the modified time, because editors and clocks can lie about times.

### FR-04 · Permission engine — `policy/`

**Four modes:** `ask` (ask before changes), `accept-edits` (file edits OK, commands ask),
`plan` (read-only), `bypass` (everything OK, **refused unless inside a container**).

**Rules** like `Bash(git push:*)` or `Edit(src/**)` come from 3 files and are combined:
`~/.forge/settings.json` (user) → `.forge/settings.json` (project) → `.forge/settings.local.json`
(local). **Deny always wins**, then ask, then allow.

**Order of checks** (top of `policy/engine.py`):
1. Built-in rules nobody can switch off: never read `.env`/keys, never edit FORGE's own settings
   or `.git/`, never write outside the project, never force-push, never `rm -rf /`.
2. Plan mode → anything that changes things is denied.
3. Your deny rules → ask rules → allow rules.
4. Otherwise the mode decides.

**Why parse the shell instead of using regex?** (`policy/shell_ast.py`)
A regex looking for `git push -f` misses `sh -c 'git push -f'`, `$(git push -f)`, `r\m -rf /`,
`$'\x72m'` (hex for "rm") and many more. We use **tree-sitter**, which builds the real syntax
tree that bash itself would see. Then we walk it and pull out *every* command, including ones
hidden inside `&&`, pipes, `$(…)`, `sudo`, `env`, `timeout`, `xargs`, `find -exec`, `sh -c` and
`eval`. Each one is judged; the strictest answer wins. If something can't be worked out (syntax
error, command name stored in a variable) we **fail closed**: ask, or deny in headless mode.
Look at `tests/unit/policy/test_shell_ast.py` to see every trick that is caught.

### FR-05 · Plan mode — `orchestrator/plan.py`

1. Start in `plan` mode (`/plan` in the terminal, or `--permission-mode plan`).
2. FORGE can only read. It explores, then calls `ExitPlanMode` with a Markdown plan.
3. You choose **approve**, **edit** (change the text) or **reject** (with or without feedback).
4. Approve/edit → the numbered steps become the **live to-do list**, the mode changes to
   `accept-edits`, and only now can files change. Reject with feedback → FORGE revises the plan.

### Extra pieces built early (needed by later steps)
- `llm/anthropic_provider.py`, `llm/openai_provider.py`: the two model providers (FR-15 needs 2).
- `llm/fake.py`: a **scripted fake model** so tests run offline and give the same result every time.
- `interface/headless.py`: `forge -p "goal" --output-format stream-json` and the exit codes (FR-14).

### How to check Step 2 yourself
```powershell
uv run pytest -q                        # 162 tests
uv run pytest -q tests/unit/policy      # just the permission engine
$env:ANTHROPIC_API_KEY = "sk-ant-..."
uv run forge                            # then type /plan, then a goal
```

### Problems we hit and fixed (good viva material)
- `tree-sitter-language-pack` downloaded grammars from GitHub on first use and **timed out on
  Windows**, so we switched to `tree-sitter-bash`, which ships the grammar inside the package (ADR-003).
- Git Bash reports folders as `/c/Users/...`; we use `pwd -W` on Windows to get `C:/Users/...`.
- On Windows, Esc restarts the shell rather than sending Ctrl+C, so the shell returns to the
  state of the **last completed** command. Tests check that rule on both systems.

**Viva questions**
- *What happens if the model asks to edit a file it never read?* `NOT_READ` error with a hint to Read first.
- *How do you stop `sh -c "git push --force"`?* The parser finds the inner command; force-push is a built-in deny.
- *Why does deny always win?* So a broad allow rule can never accidentally override a safety rule.
- *How can Esc not corrupt a file?* Writes are temp-file-then-rename with no `await` inside, so cancellation can't land mid-write.
- *Why are tool schemas sorted by name?* So the prompt is identical every turn → provider prompt caching works (needed for FR-08).

---

## Step 3 — (next) Subagents, worktrees, context, memory, checkpoints

*Filled in when Step 3 is done.*
