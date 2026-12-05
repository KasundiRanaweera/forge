# FORGE: prompt-cache results (FR-08)

Last recorded 2026-12-05 22:25. Synthetic cassettes are left out.

Cache-hit rate = cached input tokens / all input tokens, over every model call.

| Scenario | Provider | Model calls | Input tokens | Cached | Output tokens | Cache hits |
|---|---|---|---|---|---|---|
| bugfix | `openai` | 7 | 17,343 | 13,312 | 437 | 76.8% |
| feature_plan | `openai` | 19 | 66,235 | 56,448 | 2,553 | 85.2% |
| rename | `openai` | 17 | 45,713 | 39,808 | 1,216 | 87.1% |

**Overall cache-hit rate: 84.7%** (target >= 60%).

The prompt prefix (system prompt, tools, environment, skills, memory) never changes within a session, so every call after the first can reuse it. Providers only cache prefixes of 1,024+ tokens, so the very first call of a session is always a miss.
