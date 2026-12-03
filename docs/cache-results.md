# FORGE: prompt-cache results (FR-08)

Last recorded 2026-12-03 10:58. Synthetic cassettes are left out.

Cache-hit rate = cached input tokens / all input tokens, over every model call.

| Scenario | Provider | Model calls | Input tokens | Cached | Output tokens | Cache hits |
|---|---|---|---|---|---|---|
| bugfix | `openai` | 13 | 31,782 | 26,752 | 831 | 84.2% |
| feature_plan | `openai` | 14 | 38,078 | 30,592 | 1,505 | 80.3% |
| rename | `openai` | 20 | 49,717 | 43,520 | 1,470 | 87.5% |

**Overall cache-hit rate: 84.4%** (target >= 60%).

The prompt prefix (system prompt, tools, environment, skills, memory) never changes within a session, so every call after the first can reuse it. Providers only cache prefixes of 1,024+ tokens, so the very first call of a session is always a miss.
