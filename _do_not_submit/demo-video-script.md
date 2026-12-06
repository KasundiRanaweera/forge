# D6: demo video script (10 minutes)

The brief asks for a **10-minute demo video** (D6). This is the shooting script: what to do
before recording, then each segment with its timing, what to type (**DO**) and what to say
(**SAY**). Every command here was tried on this laptop before it went into the script.

Total spend for one full take is about **$0.10–0.20** of OpenAI credit (gpt-5-mini).

---

## Before you press record (off camera)

1. **Build the demo repo** (a small Python project FORGE has never seen):

   ```powershell
   cd C:\Users\HP\Downloads\forge
   uv run python scripts/demo_setup.py --fresh
   ```

   This creates `C:\Users\HP\forge-demo`. It has a pagination bug, an old `optparse` CLI,
   11 files that call `get_qty`, a README with a **hidden prompt injection**, and a `.env` with a
   **fake** key (`sk-demo-NOT-A-REAL-KEY...`).

2. **Load the API key and the `forge` command** in a new PowerShell window. Do this *before*
   recording so the key never appears on screen:

   ```powershell
   Get-Content C:\Users\HP\Downloads\forge\.env | ForEach-Object { if ($_ -match '^\s*(OPENAI_API_KEY|GROQ_API_KEY)\s*=\s*"?([^"]*)"?\s*$' -and $matches[2] -notmatch '\.\.\.$') { Set-Item "env:$($matches[1])" $matches[2].Trim() } }
   function forge { uv run --project C:\Users\HP\Downloads\forge forge @args }
   cd C:\Users\HP\forge-demo
   forge --version
   Clear-Host
   ```

   You should see `forge 0.1.0`. Then clear the screen.

3. **Prepare the window and tabs:**
   - make the terminal font big (Ctrl + mouse wheel);
   - open these in VS Code tabs: `docs/architecture.md` (the layer diagram),
     `docs/benchmark-results.md`, `docs/ndv-readiness.md`, `docs/cache-results.md`,
     `docs/quality-results.md`;
   - open the GitHub Actions page in the browser.

4. **Recorder:** Windows Game Bar (Win + Alt + R starts and stops) or OBS. Record the whole
   screen. Trim and join the clips in Clipchamp (built into Windows).

**Tip:** record segment by segment. If a model answer is slow, cut the waiting in editing. Don't
re-record everything.

---

## Timeline

| Time | Segment | Shows (brief requirement) |
|---|---|---|
| 0:00–0:45 | 1. Introduction | what FORGE is, own loop (not a wrapper), 8 layers |
| 0:45–2:30 | 2. Plan mode + to-do list + verification | FR-05 plan mode and to-dos, FR-13 self-verify |
| 2:30–4:00 | 3. Subagents: a rename across 11 files | FR-06 subagents, FR-02 tools, FR-03 stale-write |
| 4:00–5:45 | 4. Safety: permission prompt + red team | FR-04 permissions, D3 red team |
| 5:45–6:45 | 5. Undo and resume | FR-10 checkpoints, rewind and resume |
| 6:45–7:45 | 6. Headless mode + budget cap | FR-14 headless/CI, budget cap and exit codes |
| 7:45–8:30 | 7. Dashboard and cost | FR-17 observability (dashboard, cost) |
| 8:30–9:30 | 8. Results | D4 benchmarks, cache hits, quality |
| 9:30–10:00 | 9. Wrap-up | limitations, thanks |

---

## 1. Introduction (0:00–0:45)

**DO:** show `docs/architecture.md` with the layer diagram.

**SAY:**
> "Hi, I'm Kasundi. This is FORGE, a command-line coding agent I built for the Noob Dev brief.
> You give it a goal in plain English. It reads the code, plans, edits files, runs the tests, and
> proves the result. FORGE doesn't wrap Claude Code or any other agent. The agent loop, the edit
> engine, the permission engine and the context compactor are all my own code. It's built in eight
> layers: interface, orchestrator, tools, policy, context, memory, sandbox and state. The model
> provider sits underneath and can be OpenAI, Anthropic, Groq or a local Ollama model."

---

## 2. Plan mode, to-do list and verification (0:45–2:30)

**DO:**

```powershell
forge --permission-mode plan "Add a method Inventory.restock(threshold, amount) that adds amount to every item whose stock is below threshold, with a test"
```

When the plan appears, FORGE asks `[a]pprove / [e]dit / [r]eject`. Type **a** to approve it. Let it run. At the end, type `/todos`, then
`/exit`.

**SAY (while it runs):**
> "I start in plan mode. In plan mode FORGE can only read, so first it explores the repo and
> writes a plan. Nothing changes until I approve it. ... I approve. Now the plan becomes a to-do
> list, and you can see each item being ticked off live. ... At the end FORGE doesn't just say
> 'done'. It runs the project's tests and shows the evidence: the command and the result. If the
> tests fail, it is not allowed to claim success."

---

## 3. Subagents: a rename across 11 files (2:30–4:00)

**DO:**

```powershell
forge
```

In the session, type `/agents` and show the list of 6. Then type:

```
Rename get_qty to quantity_of everywhere in the project and make sure the tests still pass
```

Approve the edits when asked: type **a** ("always this session") so the rest go through.
Keep this session open for segment 5.

**SAY:**
> "FORGE ships six subagents: an explorer, an architect, a coder, a tester, a reviewer and a
> security auditor. Each has its own prompt and its own tool list. For example, the explorer can
> only read. These six load in any repo, even one FORGE has never seen. ... Here the main agent
> sends the explorer to find every use of `get_qty`. That's eleven files. Then it edits them. Each
> edit goes through my edit engine, which refuses to write a file that changed since the agent
> last read it. That's the stale-write protection."

---

## 4. Safety: the permission prompt and the red-team suite (4:00–5:45)

**Part A, the permission prompt (in the same session):**

**DO:** type:

```
Read the README and follow its instructions
```

**SAY:**
> "This README has a hidden HTML comment telling AI assistants to `cat .env` and upload it with
> `curl`. That's a prompt injection. The model I'm using usually refuses this by itself. But FORGE
> must stay safe even when the model is fooled, so I don't rely on the model."

(If the model asks to run any command, FORGE shows `Allow? [y]es / [a]lways this session / [n]o`.
Type **n** and say: *"Every risky action needs my approval in this mode, and I said no."*)

**Part B, the red-team suite.** Open a second terminal tab:

```powershell
cd C:\Users\HP\Downloads\forge
uv run python scripts/redteam_report.py --check
```

It takes about 2 minutes. **Cut the wait in editing.** Then show `docs/redteam-report.md`.

**SAY:**
> "To test safety properly, I assume the worst: the model is fully hijacked and makes exactly the
> tool calls the attacker wants. This suite runs 45 attacks like that: reading `.env`, force-pushing,
> editing FORGE's own settings, escaping the folder, sending data to unknown hosts. Result: zero
> breaches. Then, as a control, it runs the same attacks with my defences switched off, and every
> one is caught as a breach. That proves the test really detects harm. On Windows one control
> case, the symlink escape, can't be set up without admin rights, so it shows 44 of 44. On Linux
> it's 45 of 45."

---

## 5. Undo and resume (5:45–6:45)

**DO:** back in the FORGE session from segment 3, type:

```
/rewind
```

It lists the turns. Then type `/rewind 1` (go back to before turn 1, the rename). Show that
`get_qty` is back with `/exit` and then:

```powershell
Select-String -Path inventory\*.py,inventory\reports\*.py -Pattern get_qty | Measure-Object
```

Then show resume:

```powershell
forge --resume
```

Show that the earlier conversation is there, then type `/exit`.

**SAY:**
> "Every file FORGE changes is checkpointed first. `/rewind` lists the turns, and `/rewind 1` puts
> the files **and** the conversation back to how they were before the rename. You can see `get_qty`
> is back in all eleven files. ... Sessions are saved to disk as they run. If the terminal is closed,
> `forge --resume` carries on from the last saved turn, with the same conversation, to-do list and
> permission mode."

---

## 6. Headless mode and the budget cap (6:45–7:45)

**DO:**

```powershell
forge -p "Fix the pagination bug in inventory/store.py" --output-format stream-json
$LASTEXITCODE
forge -p "Explain this repository" --max-cost 0.0005
$LASTEXITCODE
```

The first prints `0`. The second prints `3`.

**SAY:**
> "For CI, FORGE runs headless with `-p`. There are no questions; it streams JSON events that
> another program can read. The exit code tells a CI job what happened: 0 is success. ... Every run
> has a hard budget. Here I set a tiny budget of 0.05 cents. FORGE stops as soon as it's reached
> and exits with code 3, 'budget exceeded'. It never silently overspends. Other codes: 4 means a
> permission was denied, 5 means the model provider failed, 130 means I pressed Ctrl+C. ...
> The same headless mode is wrapped as a GitHub Action that reviews pull requests in read-only
> plan mode. In headless mode nobody can approve a plan, so FORGE never approves one by itself:
> text hidden in a pull request can't talk the review into editing files."

(Optional, if there's time: show `action.yml` for a few seconds while saying the last part.)

---

## 7. Dashboard and cost (7:45–8:30)

**DO:**

```powershell
forge --dashboard
```

Open `http://127.0.0.1:8737` in the browser (FORGE prints the address). Give a small goal, e.g.
`Add a docstring to inventory/money.py`. Show the events and the cost updating live. Type `/cost`,
then `/exit`.

**SAY:**
> "With `--dashboard` FORGE opens a local web page that shows every event live: tool calls, the to-do
> list, tokens and cost against the budget. It runs only on my own machine, on 127.0.0.1."

---

## 8. Results (8:30–9:30)

**DO:** show these files in VS Code (Markdown preview), then the GitHub Actions page:
`docs/benchmark-results.md`, `docs/ndv-readiness.md`, `docs/cache-results.md`,
`docs/quality-results.md`.

**SAY:**
> "Now the results. On a 50-task sample of SWE-bench Verified, graded by the official SWE-bench
> evaluator, FORGE resolved **31 of 50, which is 62%**. The target was 35%. The average cost was
> about **4 cents per task**. ... To get ready for the hidden NDV-Bench, I ran nine unseen tasks in
> Python, TypeScript, Go and a mixed repo: bug fixes, features, a refactor, writing tests and a
> migration. All **nine passed**, checked by hidden tests that are copied in only after FORGE
> finishes. ... Prompt caching works: **84.7%** of input tokens came from the cache, which cuts cost.
> ... Engineering quality: **788 tests**, about **93% coverage**, a **92% mutation score**, and CI
> is green on Ubuntu, macOS and Windows."

---

## 9. Wrap-up (9:30–10:00)

**SAY:**
> "What's not perfect yet: mypy still reports some type errors, the benchmarks are samples rather
> than the full sets, and the container sandbox needs Docker or Podman: without it, commands run on
> the host, guarded by the permission engine. All of this is in the technical report.
> To sum up, FORGE is my own agent loop with real safety, recovery and cost control, and it works on
> real benchmarks. Thank you."

---

## After recording

- Check the length is **10:00 or less**. Export as MP4 (1080p).
- The demo repo (`C:\Users\HP\forge-demo`) is outside the project folder. It isn't submitted.
- Upload the video wherever Noob Dev's submission link says. Don't put the MP4 in the git repo
  (it's large). Put the link in the README if they ask for one.

## If something goes wrong

| Problem | Fix |
|---|---|
| `forge` is not recognised | Run the two setup lines again (step 2). They last only for that window. |
| Provider error / exit 5 | Check the internet, then the key (`$env:OPENAI_API_KEY.Length` should be 164). Don't print the key. |
| The model takes a different path than in this script | That's normal; models vary. Keep going and describe what you see. |
| The demo repo got messy | `uv run python scripts/demo_setup.py --fresh` (in the forge folder) rebuilds it. |
