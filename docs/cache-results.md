# FORGE: prompt-cache results (FR-08)

Recorded 2026-12-02 11:58 with provider `groq`.

Cache-hit rate = cached input tokens / all input tokens, over every model call.

| Scenario | Model calls | Input tokens | Cached | Output tokens | Cache hits |
|---|---|---|---|---|---|
| bugfix | 21 | 62,855 | 14,592 | 2,087 | 23.2% |
| feature_plan | 14 | 43,659 | 768 | 2,175 | 1.8% |
| rename | 30 | 96,182 | 34,304 | 3,173 | 35.7% |

**Overall cache-hit rate: 24.5%** (target >= 60%).

The prompt prefix (system prompt, tools, environment, skills, memory) never changes within a session, so every call after the first can reuse it. Providers only cache prefixes of 1,024+ tokens, so the very first call of a session is always a miss.
