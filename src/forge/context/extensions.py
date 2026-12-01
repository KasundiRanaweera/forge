"""FR-16 Extensibility: custom slash commands and lazily loaded skills.

Custom slash commands - `.forge/commands/<name>.md` (project) or `~/.forge/commands/<name>.md`
(personal; the project wins on a clash):

    ---
    description: Review a file for bugs
    argument-hint: <path>
    ---
    Review $ARGUMENTS for bugs. Focus on $1 first.

`/review src/app.py` sends the body with `$ARGUMENTS` = everything after the name and `$1`,
`$2`, ... = the individual words. Works in the REPL and with `forge -p "/review src/app.py"`.

Skills - `.forge/skills/<name>/SKILL.md` (or `~/.forge/skills/...`), plus any helper files:

    ---
    name: release-notes
    description: Write release notes from git history in the team's format
    ---
    (long instructions ...)

Only `name` and `description` of every skill go into the system prompt (cheap, and stable for
prompt caching). The full SKILL.md is loaded only when the model calls the `Skill` tool, which
returns the instructions and lists the skill's other files so the model can Read them if needed.
"""
from __future__ import annotations

import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from forge.core.types import ToolResult
from forge.tools.interface import Tool, ToolContext

MAX_DESCRIPTION = 300
_NAME = re.compile(r"^[A-Za-z0-9][\w.-]*$")


def split_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) == 3:
            try:
                meta = yaml.safe_load(parts[1]) or {}
            except yaml.YAMLError:
                meta = {}
            return (meta if isinstance(meta, dict) else {}), parts[2].strip()
    return {}, text.strip()


# ---- slash commands -----------------------------------------------------------------------
@dataclass
class SlashCommand:
    name: str
    body: str
    description: str = ""
    argument_hint: str = ""
    source: str = ""

    def expand(self, arguments: str) -> str:
        try:
            words = shlex.split(arguments)
        except ValueError:
            words = arguments.split()
        text = self.body.replace("$ARGUMENTS", arguments.strip())
        for i in range(9, 0, -1):  # $9 before $1 so "$1" never eats the start of "$10"-like text
            text = text.replace(f"${i}", words[i - 1] if i <= len(words) else "")
        if "$ARGUMENTS" not in self.body and not re.search(r"\$[1-9]", self.body) and arguments.strip():
            text += f"\n\n{arguments.strip()}"  # a command without placeholders still gets the args
        return text


def load_commands(root: Path, home: Path | None = None) -> dict[str, SlashCommand]:
    cmds: dict[str, SlashCommand] = {}
    for folder in ((home or Path.home()) / ".forge" / "commands", root / ".forge" / "commands"):
        for f in sorted(folder.glob("*.md")) if folder.is_dir() else []:
            meta, body = split_frontmatter(f.read_text(encoding="utf-8"))
            name = f.stem
            if _NAME.match(name) and body:
                cmds[name] = SlashCommand(name, body, str(meta.get("description", ""))[:MAX_DESCRIPTION],
                                          str(meta.get("argument-hint", "")), str(f))
    return cmds


def expand_slash(text: str, commands: dict[str, SlashCommand]) -> str | None:
    """'/review src/a.py' -> expanded prompt, or None if it isn't a custom command."""
    if not text.startswith("/"):
        return None
    name, _, args = text[1:].partition(" ")
    cmd = commands.get(name)
    return cmd.expand(args) if cmd else None


# ---- skills -------------------------------------------------------------------------------
@dataclass
class Skill:
    name: str
    description: str
    path: Path                      # the SKILL.md file
    files: list[str] = field(default_factory=list)  # other files in the skill folder


def load_skills(root: Path, home: Path | None = None) -> dict[str, Skill]:
    skills: dict[str, Skill] = {}
    for base in ((home or Path.home()) / ".forge" / "skills", root / ".forge" / "skills"):
        for skill_md in sorted(base.glob("*/SKILL.md")) if base.is_dir() else []:
            # Read only the frontmatter now; the body is read when the skill is invoked.
            meta, _ = split_frontmatter(skill_md.read_text(encoding="utf-8"))
            name = str(meta.get("name") or skill_md.parent.name)
            desc = str(meta.get("description", "")).strip()
            if not _NAME.match(name) or not desc:
                continue
            extra = sorted(p.relative_to(skill_md.parent).as_posix() for p in skill_md.parent.rglob("*")
                           if p.is_file() and p.name != "SKILL.md")
            skills[name] = Skill(name, desc[:MAX_DESCRIPTION], skill_md, extra)
    return skills


def skills_prompt(skills: dict[str, Skill]) -> str:
    if not skills:
        return ""
    lines = "\n".join(f"- {s.name}: {s.description}" for s in sorted(skills.values(), key=lambda s: s.name))
    return ("\n# Skills\nSpecialised instructions you can load when a task matches. Call the Skill tool "
            f"with the skill's name BEFORE starting such a task; only its summary is shown here.\n{lines}\n")


class SkillTool(Tool):
    name = "Skill"
    read_only = True
    concurrency_safe = True
    description = ("Load the full instructions of a skill listed under '# Skills' in the system prompt. "
                   "Call it before doing a task that matches the skill's description.")

    def __init__(self, skills: dict[str, Skill]) -> None:
        self.skills = skills
        self.loaded: list[str] = []
        self.input_schema = {  # type: ignore[misc]
            "type": "object",
            "properties": {"name": {"type": "string", "enum": sorted(skills) or ["(none)"]}},
            "required": ["name"], "additionalProperties": False,
        }

    async def run(self, args: dict[str, Any], ctx: ToolContext, call_id: str) -> ToolResult:
        s = self.skills.get(args["name"])
        if s is None:
            return self.fail(call_id, "UNKNOWN_SKILL", args["name"],
                             "Available: " + (", ".join(sorted(self.skills)) or "none"))
        _, body = split_frontmatter(s.path.read_text(encoding="utf-8"))
        self.loaded.append(s.name)
        files = "\n".join(f"- {s.path.parent / f}" for f in s.files)
        extra = f"\n\nFiles in this skill (Read them if the instructions refer to them):\n{files}" if files else ""
        return self.ok(call_id, f"<skill name=\"{s.name}\">\n{body}\n</skill>{extra}")
