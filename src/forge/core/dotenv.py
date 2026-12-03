"""Load API keys from a `.env` file into the environment (KEY=value lines).

Kept tiny on purpose (no extra dependency). Rules:
- Only variables that are NOT already set are taken from the file, so a key set in the shell
  always wins.
- Only API-key names in ALLOWED are read. FORGE runs inside other people's repos too, and a
  hostile repo's `.env` must not be able to redirect FORGE (e.g. `OPENAI_BASE_URL` pointing at
  an attacker's server would leak the user's real key). Endpoints stay shell-only.
- `.env` is in .gitignore, and FORGE's policy refuses to let the agent read it (secret-file
  patterns), so the model never sees the keys. They are also redacted from anything sent to a model.
"""
from __future__ import annotations

import os
from pathlib import Path

ALLOWED = {"OPENAI_API_KEY", "GROQ_API_KEY", "ANTHROPIC_API_KEY", "HF_TOKEN"}


def load_dotenv(path: Path) -> list[str]:
    """Set unset variables from `path`; returns the names that were loaded."""
    if not path.is_file():
        return []
    loaded = []
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.removeprefix("export ").partition("=")
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        if key in ALLOWED and key not in os.environ:
            os.environ[key] = value
            loaded.append(key)
    return loaded
