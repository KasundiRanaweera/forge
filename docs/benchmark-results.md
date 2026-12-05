# D4 SWE-bench Verified local trial

**Date:** 3 December 2026  
**Run ID:** `forge-local-20261203`  
**Dataset:** `princeton-nlp/SWE-bench_Verified`  
**Evaluator:** SWE-bench 4.1.0, running in WSL with Docker

The cloud grader's API-key endpoint was unavailable, so the five existing trial predictions were
checked with the official local harness. SWE-bench skipped the prediction with an empty patch and
ran the other four. Each patch applied, but none resolved its task.

| Instance | Result | Test details |
| --- | --- | --- |
| `django__django-11790` | Unresolved | Both target username-field max-length tests failed. |
| `django__django-14631` | Unresolved | Both target tests for disabled `DateTimeField` callable initial values failed. |
| `matplotlib__matplotlib-20826` | Unresolved | Target `test_shared_axes_clear[png]` failed. |
| `matplotlib__matplotlib-22871` | Unresolved | Target `test_offset_changes` passed, but `test_concise_formatter_show_offset[t_delta5-]` failed. |
| `sympy__sympy-22714` | Not evaluated | Prediction had an empty patch. |

**Summary:** 5 predictions submitted; 4 completed, 1 empty patch, 0 resolved out of 4 evaluated,
and 0 evaluator errors. The model-generation trial cost about $0.50 in total; local grading used
no model API.

This was only the five-task trial, not the full 50-task D4 benchmark. At that point, the 50-task run
was paused while FORGE's benchmark prompt was improved and checked on a fresh small trial.

## Patch review

- `django__django-11790` tried to set the username widget's `maxlength`, but both target tests
  still failed.
- `django__django-14631` added fake `asgiref` modules and pytest startup files instead of changing
  Django's form behavior; the target tests still failed.
- `matplotlib__matplotlib-20826` modified private tick-state dictionaries and added broad exception
  fallbacks, but the target test still failed.
- `matplotlib__matplotlib-22871` passed the target test but failed an existing formatter test.

The runner prompt now explicitly forbids test-setup changes and fake dependencies, and asks FORGE
to run a focused test when possible.

## One-task prompt check

The first prompt revision was checked on `pytest-dev__pytest-10081`. Its patch resolved the issue:
**1/1 resolved, 0 evaluator errors**. Generation cost was **$0.141** (about **$0.64** cumulative
across the six predictions); local grading took about 17 minutes and used no model API.

The patch also added `repro_test.py`, a skipped reproduction test, despite the instruction not to
modify tests. The prompt was strengthened to forbid adding any tests or reproduction scripts. A
second prompt check generated a source-only patch for `sympy__sympy-13877`; see below. Neither
small check establishes the required 50-task benchmark result.

## Second strict-prompt check (not locally graded)

The stricter prompt generated a patch for `sympy__sympy-13877` for **$0.020**, bringing the
seven-prediction generation total to **about $0.66**. The patch changes only
`sympy/matrices/matrices.py`; it wraps `cancel(ret)` in a `TypeError`/`ValueError` handler and keeps
the unsimplified expression if cancellation raises. It did not add or modify tests, reproduction
scripts, or test configuration.

The local SWE-bench evaluator resolved this task: **1/1 resolved, 0 evaluator errors**, in about
20.5 minutes. This confirms one task followed the stricter file-change restriction and passed its
official tests, but a one-task sample is not evidence that the full 50-task threshold is met.

Across all prompt versions so far, 2 of 6 non-empty patches resolved and one prediction was empty.
Because the prompt changed between trials, that combined rate is not a valid estimate of the latest
prompt's performance. The latest prompt has only one graded task.

The runner now accepts `--output-dir` so the final 50-task run can keep its results separate from
these prompt trials. Use `benchmarks/swebench/final` for the official run; the default directory
still contains the mixed-prompt trial history. The selected $0.06-per-task cap limits the maximum
additional generation spend to $3.00 for 50 tasks, or about $3.66 including these trials. This
respects the project's roughly $4 total-spend limit but may reduce solve quality; the final
resolution rate must still be measured.

## Final 50-task generation (grading incomplete)

The clean final sample has **50 unique task IDs**, 50 result rows and 50 predictions. Four patches
are empty. Recorded model-generation cost is **$2.16049** for this run, averaging **$0.043 per
task**; earlier prompt trials are recorded separately above. The Windows cp1252 output failure was
fixed by forcing UTF-8 in the FORGE subprocess, and the failed task was retried before generation
completed. The recorded results and predictions are in `benchmarks/swebench/final/`.

The predictions were evaluated with the official SWE-bench 4.1.0 local harness in WSL. Of the 46
non-empty patches, 14 have completed grading: **10 resolved and 4 unresolved**. The first attempt
reported evaluator errors for the other 32 tasks because Docker Hub image pulls failed. A retry
with the same run ID was stopped after over an hour with only those 14 task reports available. The
logs showed Docker registry DNS failures, although direct WSL HTTPS access and a small Docker image
pull later succeeded.

A subsequent retry was launched from the repository directory rather than the original WSL
benchmark directory. Since the harness stores task logs under the relative path
`logs/run_evaluation`, it wrote to a different folder and did not reuse the 14 existing reports.
That retry stayed at 0/46 for about 29 minutes and created two empty task logs before it was
stopped. The harness uses a `ThreadPoolExecutor`, so the lack of child worker processes was not
evidence that worker threads failed to start.

The retry has now been restarted from the original WSL benchmark directory. The resume check
confirmed that it sees the 14 existing reports and will grade the remaining 32 non-empty patches.
This run is in progress; the final resolution rate is not yet measured.

The only completed task reports remain **10 resolved and 4 unresolved**. The 50-task resolution
rate is therefore **not yet measured**. Do not treat the partial 10/14 result as the full-sample
result or as evidence that the brief's 35% resolution target has been met.
