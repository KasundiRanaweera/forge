# FORGE: NDV-Bench readiness (D4)

A rehearsal of NDV-Bench (brief §10): fresh repos FORGE has never seen, in Python, TypeScript, Go and mixed; bug fixes, features, a refactor touching 11 files, test writing and a dependency migration. FORGE runs **fully unattended** (`forge -p … --output-format json`, accept-edits). Hidden tests are added only after FORGE finishes. Each task's hidden tests are proven fair offline: they fail on the starting repo and pass with a reference fix (`tests/unit/scripts/test_ndv_readiness.py`).

- Script: `scripts/ndv_readiness.py`; model `openai:gpt-5-mini`.

| Metric | Result | Target |
|---|---|---|
| Hidden-test pass rate | **9/9 = 100%** | ≥ 65% |
| Mean cost per task | **$0.005** | ≤ $0.60 |

| Task | Language | Kind | Result | Cost | Time | Stop reason |
|---|---|---|---|---|---|---|
| `py-bugfix` | Python | bug fix | ✅ pass | $0.003 | 52s | done |
| `py-feature` | Python | feature | ✅ pass | $0.003 | 47s | done |
| `py-refactor` | Python | refactor (11 files) | ✅ pass | $0.011 | 91s | done |
| `py-tests` | Python | test writing | ✅ pass | $0.003 | 44s | done |
| `py-migration` | Python | dependency migration | ✅ pass | $0.008 | 80s | done |
| `ts-bugfix` | TypeScript | bug fix | ✅ pass | $0.003 | 45s | done |
| `ts-feature` | TypeScript | feature | ✅ pass | $0.006 | 52s | done |
| `go-bugfix` | Go | bug fix | ✅ pass | $0.003 | 63s | done |
| `mixed-bugfix` | Python + TypeScript | bug fix (2 languages) | ✅ pass | $0.006 | 57s | done |

## Without permission to run tests

The runs above give FORGE a `.forge/settings.json` that allows the test commands (`pytest`,
`npm test`, `go test`). Hidden NDV-Bench repos won't have that file, and a headless run refuses any
command it would normally ask about. So the 9 tasks were run again on 5 Dec 2026 with those allow
rules removed: FORGE could edit files but not run any tests.

8 of 9 were scored as passing ($0.077 in total). The Go task was scored as a failure, but FORGE's
fix was correct: it had also added its own test named `TestMedianEven`, the same name as the hidden
test, and Go refuses two functions with one name in a package. With the hidden test renamed
(`TestHiddenMedianEven`, now the name in the script) the same folder passes `go test`. So FORGE
solved all 9 without running tests, though running them is still better: it is how FORGE catches
its own mistakes on harder tasks. `README.md` shows how to allow test commands for every repository
through `~/.forge/settings.json`.
