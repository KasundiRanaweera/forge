"""Layer 7 - Git worktrees for parallel writers (FR-07, ADR-005).

A git worktree is a second working folder attached to the same repository, on its own branch.
Each Implementer that edits at the same time as another gets its own worktree, so they can't
overwrite each other. Afterwards their branches are merged one by one in an *integration*
worktree, and the final result is applied to your working folder in one go.

Design points
  * The base commit captures your CURRENT working folder, including uncommitted and untracked
    files, using a private git index - your branch, index and stash are never touched.
  * Worktrees live inside `.git/forge-worktrees/`, so they never show up as untracked files.
  * FORGE commits inside worktrees with its own author name, so no git identity is needed.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

FORGE_ENV = {"GIT_AUTHOR_NAME": "FORGE", "GIT_AUTHOR_EMAIL": "forge@localhost",
             "GIT_COMMITTER_NAME": "FORGE", "GIT_COMMITTER_EMAIL": "forge@localhost"}


class GitError(RuntimeError):
    pass


def git(cwd: Path, *args: str, env: dict[str, str] | None = None, check: bool = True,
        input_: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    r = subprocess.run(["git", *args], cwd=cwd, env={**os.environ, **FORGE_ENV, **(env or {})},
                       capture_output=True, input=input_, timeout=120)
    if check and r.returncode != 0:
        raise GitError(f"git {' '.join(args)}: {r.stderr.decode('utf-8', 'replace').strip()}")
    return r


def is_git_repo(root: Path) -> bool:
    return git(root, "rev-parse", "--is-inside-work-tree", check=False).returncode == 0


@dataclass
class MergeOutcome:
    branch: str
    status: str                      # "merged" | "conflict" | "empty"
    conflicted: list[str] = field(default_factory=list)


class WorktreeManager:
    def __init__(self, root: Path, session_id: str) -> None:
        self.root = root.resolve()
        common = git(self.root, "rev-parse", "--git-common-dir").stdout.decode().strip()
        self.git_dir = (self.root / common).resolve()
        self.base_dir = self.git_dir / "forge-worktrees"
        self.session_id = session_id
        self.prefix = f"forge/{session_id}"

    # ---- base snapshot ---------------------------------------------------------------------
    def snapshot_commit(self) -> str:
        """A commit holding the working folder exactly as it is now (tracked + untracked,
        respecting .gitignore), parented on HEAD when there is one."""
        index = self.git_dir / f"forge-snapshot-{self.session_id}.index"
        env = {"GIT_INDEX_FILE": str(index)}
        try:
            git(self.root, "add", "-A", env=env)
            git(self.root, "rm", "-r", "-q", "--cached", "--ignore-unmatch", ".forge", env=env)
            tree = git(self.root, "write-tree", env=env).stdout.decode().strip()
        finally:
            index.unlink(missing_ok=True)
        head = git(self.root, "rev-parse", "--verify", "-q", "HEAD", check=False)
        parent = ["-p", head.stdout.decode().strip()] if head.returncode == 0 else []
        return git(self.root, "commit-tree", tree, *parent, "-m", "forge: base snapshot").stdout.decode().strip()

    # ---- worktrees -------------------------------------------------------------------------
    def create(self, name: str, base: str) -> tuple[Path, str]:
        path = self.base_dir / f"{self.session_id}-{name}"
        branch = f"{self.prefix}/{name}"
        if path.exists():
            self.remove(path)
        git(self.root, "worktree", "add", "-f", "-b", branch, str(path), base)
        return path, branch

    def commit_all(self, path: Path, message: str) -> str | None:
        git(path, "add", "-A")
        git(path, "rm", "-r", "-q", "--cached", "--ignore-unmatch", ".forge")
        if git(path, "diff", "--cached", "--quiet", check=False).returncode == 0:
            return None  # nothing changed
        git(path, "commit", "-q", "--no-verify", "-m", message)
        return git(path, "rev-parse", "HEAD").stdout.decode().strip()

    def changed_files(self, a: str, b: str) -> list[str]:
        out = git(self.root, "diff", "--name-only", "-z", a, b).stdout.decode()
        return [p for p in out.split("\0") if p]

    def merge(self, integration: Path, branch: str) -> MergeOutcome:
        r = git(integration, "merge", "--no-ff", "--no-edit", "-m", f"forge: merge {branch}", branch,
                check=False)
        if r.returncode == 0:
            return MergeOutcome(branch, "merged")
        conflicted = git(integration, "diff", "--name-only", "--diff-filter=U", "-z").stdout.decode()
        files = [p for p in conflicted.split("\0") if p]
        if not files:  # failed for another reason
            git(integration, "merge", "--abort", check=False)
            raise GitError(r.stderr.decode("utf-8", "replace"))
        return MergeOutcome(branch, "conflict", files)

    @staticmethod
    def has_conflict_markers(path: Path, files: list[str]) -> list[str]:
        bad = []
        for f in files:
            p = path / f
            if p.exists() and any(line.startswith(("<<<<<<< ", ">>>>>>> ")) or line == "======="
                                  for line in p.read_text("utf-8", "replace").splitlines()):
                bad.append(f)
        return bad

    def finish_merge(self, integration: Path) -> None:
        git(integration, "add", "-A")
        git(integration, "commit", "-q", "--no-verify", "--no-edit")

    def abort_merge(self, integration: Path) -> None:
        git(integration, "merge", "--abort", check=False)

    def head(self, path: Path) -> str:
        return git(path, "rev-parse", "HEAD").stdout.decode().strip()

    def patch(self, a: str, b: str) -> bytes:
        return git(self.root, "diff", "--binary", "--full-index", a, b).stdout

    def apply_to_root(self, patch: bytes) -> None:
        """Apply the integrated result to the user's working folder (working tree only)."""
        if patch.strip():
            git(self.root, "apply", "--whitespace=nowarn", "-", input_=patch)

    def remove(self, path: Path) -> None:
        git(self.root, "worktree", "remove", "--force", str(path), check=False)
        if path.exists():
            shutil.rmtree(path, ignore_errors=True)
        git(self.root, "worktree", "prune", check=False)

    def delete_branch(self, branch: str) -> None:
        git(self.root, "branch", "-D", branch, check=False)
