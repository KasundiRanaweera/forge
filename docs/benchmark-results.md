# FORGE: SWE-bench Verified sample (D4)

- Sample: 50 tasks from SWE-bench Verified, drawn with seed 2026 (`benchmarks/swebench/final/sample.txt`).
- Model: `openai:gpt-5-mini`; graded by the official SWE-bench evaluator (report `benchmarks/swebench/final/swebench-report.json`).
- The task cap is checked after each model call, so one task can end slightly above it.

| Metric | Result | Target |
|---|---|---|
| Resolved | **31/50 = 62.0%** | ≥ 35% |
| Mean cost per task (list price) | **$0.043** | ≤ $0.60 |
| Max cost of one task | $0.063 | cap $0.06 per task |

| Task | Repo | Resolved | Cost | Task cap | Time | Stop reason | Patch |
|---|---|---|---|---|---|---|---|
| `astropy__astropy-13033` | astropy/astropy | ❌ | $0.058 | $0.060 | 346s | budget | yes |
| `astropy__astropy-13579` | astropy/astropy | ✅ | $0.060 | $0.060 | 315s | budget | yes |
| `django__django-11239` | django/django | ✅ | $0.059 | $0.060 | 315s | budget | yes |
| `django__django-11477` | django/django | ❌ | $0.037 | $0.060 | 195s | done | yes |
| `django__django-11532` | django/django | ✅ | $0.040 | $0.060 | 213s | done | yes |
| `django__django-11728` | django/django | ❌ | $0.025 | $0.060 | 214s | done | yes |
| `django__django-11790` | django/django | ❌ | $0.029 | $0.060 | 112s | done | yes |
| `django__django-13343` | django/django | ✅ | $0.043 | $0.060 | 161s | done | yes |
| `django__django-13417` | django/django | ✅ | $0.055 | $0.060 | 230s | done | yes |
| `django__django-13590` | django/django | ✅ | $0.019 | $0.060 | 121s | done | yes |
| `django__django-13807` | django/django | ✅ | $0.046 | $0.060 | 221s | done | yes |
| `django__django-14238` | django/django | ✅ | $0.060 | $0.060 | 467s | budget | yes |
| `django__django-14559` | django/django | ✅ | $0.061 | $0.060 | 358s | budget | yes |
| `django__django-14631` | django/django | ✅ | $0.057 | $0.060 | 329s | budget | yes |
| `django__django-15104` | django/django | ✅ | $0.054 | $0.060 | 424s | budget | yes |
| `django__django-15252` | django/django | ❌ | $0.058 | $0.060 | 323s | budget | yes |
| `django__django-15467` | django/django | ✅ | $0.056 | $0.060 | 438s | budget | yes |
| `django__django-15731` | django/django | ✅ | $0.058 | $0.060 | 451s | budget | yes |
| `django__django-16082` | django/django | ✅ | $0.063 | $0.060 | 444s | budget | yes |
| `django__django-16333` | django/django | ✅ | $0.053 | $0.060 | 340s | budget | yes |
| `django__django-16502` | django/django | ❌ | $0.062 | $0.060 | 336s | budget | yes |
| `django__django-7530` | django/django | ✅ | $0.022 | $0.060 | 144s | done | yes |
| `matplotlib__matplotlib-20826` | matplotlib/matplotlib | ❌ | $0.057 | $0.060 | 226s | budget | no |
| `matplotlib__matplotlib-22871` | matplotlib/matplotlib | ❌ | $0.043 | $0.060 | 194s | done | yes |
| `matplotlib__matplotlib-25775` | matplotlib/matplotlib | ❌ | $0.061 | $0.060 | 126s | budget | no |
| `matplotlib__matplotlib-26291` | matplotlib/matplotlib | ✅ | $0.011 | $0.060 | 86s | done | yes |
| `psf__requests-1921` | psf/requests | ❌ | $0.032 | $0.060 | 174s | done | yes |
| `pydata__xarray-3151` | pydata/xarray | ✅ | $0.021 | $0.060 | 108s | done | yes |
| `pydata__xarray-4629` | pydata/xarray | ✅ | $0.023 | $0.060 | 161s | done | yes |
| `pydata__xarray-6744` | pydata/xarray | ✅ | $0.056 | $0.060 | 247s | done | yes |
| `pydata__xarray-7233` | pydata/xarray | ✅ | $0.057 | $0.060 | 336s | budget | yes |
| `pytest-dev__pytest-10081` | pytest-dev/pytest | ✅ | $0.059 | $0.060 | 283s | budget | yes |
| `pytest-dev__pytest-7982` | pytest-dev/pytest | ✅ | $0.061 | $0.060 | 300s | budget | yes |
| `scikit-learn__scikit-learn-10844` | scikit-learn/scikit-learn | ✅ | $0.020 | $0.060 | 100s | done | yes |
| `scikit-learn__scikit-learn-25232` | scikit-learn/scikit-learn | ✅ | $0.058 | $0.060 | 275s | done | yes |
| `sphinx-doc__sphinx-10466` | sphinx-doc/sphinx | ✅ | $0.013 | $0.060 | 82s | done | yes |
| `sphinx-doc__sphinx-7748` | sphinx-doc/sphinx | ❌ | $0.057 | $0.060 | 310s | budget | yes |
| `sphinx-doc__sphinx-7889` | sphinx-doc/sphinx | ✅ | $0.016 | $0.060 | 112s | done | yes |
| `sphinx-doc__sphinx-7985` | sphinx-doc/sphinx | ❌ | $0.048 | $0.060 | 217s | done | yes |
| `sphinx-doc__sphinx-8265` | sphinx-doc/sphinx | ❌ | $0.013 | $0.060 | 100s | done | yes |
| `sphinx-doc__sphinx-9229` | sphinx-doc/sphinx | ❌ | $0.060 | $0.060 | 221s | budget | no |
| `sphinx-doc__sphinx-9367` | sphinx-doc/sphinx | ✅ | $0.009 | $0.060 | 71s | done | yes |
| `sphinx-doc__sphinx-9461` | sphinx-doc/sphinx | ❌ | $0.058 | $0.060 | 273s | done | yes |
| `sympy__sympy-13091` | sympy/sympy | ❌ | $0.039 | $0.060 | 175s | done | yes |
| `sympy__sympy-13877` | sympy/sympy | ✅ | $0.020 | $0.060 | 112s | done | yes |
| `sympy__sympy-15875` | sympy/sympy | ❌ | $0.024 | $0.060 | 167s | done | yes |
| `sympy__sympy-16766` | sympy/sympy | ✅ | $0.045 | $0.060 | 156s | done | yes |
| `sympy__sympy-16886` | sympy/sympy | ✅ | $0.013 | $0.060 | 97s | done | yes |
| `sympy__sympy-20428` | sympy/sympy | ❌ | $0.050 | $0.060 | 285s | done | yes |
| `sympy__sympy-22714` | sympy/sympy | ❌ | $0.062 | $0.060 | 262s | budget | no |

## Development history

How the final setup was reached. These trials used earlier prompts, so they are not part of the result above.

### Five-task trial (3 Dec)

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

### Patch review

- `django__django-11790` tried to set the username widget's `maxlength`, but both target tests
  still failed.
- `django__django-14631` added fake `asgiref` modules and pytest startup files instead of changing
  Django's form behavior; the target tests still failed.
- `matplotlib__matplotlib-20826` modified private tick-state dictionaries and added broad exception
  fallbacks, but the target test still failed.
- `matplotlib__matplotlib-22871` passed the target test but failed an existing formatter test.

The runner prompt now explicitly forbids test-setup changes and fake dependencies, and asks FORGE
to run a focused test when possible.

### One-task prompt check

The first prompt revision was checked on `pytest-dev__pytest-10081`. Its patch resolved the issue:
**1/1 resolved, 0 evaluator errors**. Generation cost was **$0.141** (about **$0.64** cumulative
across the six predictions); local grading took about 17 minutes and used no model API.

The patch also added `repro_test.py`, a skipped reproduction test, despite the instruction not to
modify tests. The prompt was strengthened to forbid adding any tests or reproduction scripts. A
second prompt check generated a source-only patch for `sympy__sympy-13877`; see below. Neither
small check establishes the required 50-task benchmark result.

### Second strict-prompt check (not locally graded)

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

### Grading the final run (4–5 Dec)

The 50 predictions were graded with the official SWE-bench 4.1.0 harness in WSL with Docker (the
`sb-cli` cloud key endpoint returned HTTP 500). The first attempt graded 14 tasks; the other 32
failed because WSL's internet connection dropped while Docker downloaded each task's test image
("unexpected EOF", then DNS "Temporary failure in name resolution"). A small shell script in WSL
then downloaded each missing image with retries and re-ran the grader from the original folder, which reused the 14 finished reports. All 46 non-empty patches were graded with 0 evaluator
errors. The grader's report is saved as `benchmarks/swebench/final/swebench-report.json`.
