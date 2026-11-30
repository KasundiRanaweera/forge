"""Layer 6 - Code index: tree-sitter symbol graph + embedding search (FR-09, ADR-009).

Answers "where is X defined / used" from in-memory dictionaries, so a query is a dict lookup
(well under the 300 ms target, even on 100k+ lines). Building the index is the slow part, so:

  * grammars are bundled wheels (python, javascript, typescript/tsx, go): nothing downloads;
  * the index is saved to .forge/index/index.json and reloaded next session;
  * it updates incrementally: FORGE's own edits update the changed file at once
    (Session.change_listeners), and before a query, files whose mtime/size changed on disk
    (edited by you or by Bash) are re-parsed, at most once every REFRESH_S seconds.
"""
from __future__ import annotations

import gzip
import json
import os
import subprocess
import threading
import time
from dataclasses import asdict, dataclass
from functools import cache
from pathlib import Path
from typing import Any

import numpy as np

from forge.memory.embeddings import HashingEmbedder
from forge.memory.interface import SymbolHit

INDEX_VERSION = 2
REFRESH_S = 2.0
MAX_FILE_BYTES = 1_000_000
SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", ".forge", "dist", "build",
             ".mypy_cache", ".pytest_cache", ".tox", "target", "vendor"}

# extension -> grammar name
EXT = {".py": "python", ".pyi": "python", ".js": "javascript", ".jsx": "javascript",
       ".mjs": "javascript", ".cjs": "javascript", ".ts": "typescript", ".tsx": "tsx", ".go": "go"}

# node type -> symbol kind, per grammar (the name comes from the node's `name` field)
DEFS: dict[str, dict[str, str]] = {
    "python": {"function_definition": "function", "class_definition": "class"},
    "javascript": {"function_declaration": "function", "class_declaration": "class",
                   "method_definition": "method", "generator_function_declaration": "function"},
    "go": {"function_declaration": "function", "method_declaration": "method", "type_spec": "type"},
}
DEFS["typescript"] = {**DEFS["javascript"], "interface_declaration": "interface",
                      "type_alias_declaration": "type", "enum_declaration": "enum",
                      "abstract_class_declaration": "class"}
DEFS["tsx"] = DEFS["typescript"]
CLASS_KINDS = {"class", "interface"}
IDENT_TYPES = {"identifier", "property_identifier", "type_identifier", "field_identifier",
               "shorthand_property_identifier"}


@cache
def parser_for(lang: str):  # type: ignore[no-untyped-def]
    from tree_sitter import Language, Parser
    if lang == "python":
        import tree_sitter_python as m
        return Parser(Language(m.language()))
    if lang == "javascript":
        import tree_sitter_javascript as m
        return Parser(Language(m.language()))
    if lang in ("typescript", "tsx"):
        import tree_sitter_typescript as m
        return Parser(Language(m.language_typescript() if lang == "typescript" else m.language_tsx()))
    if lang == "go":
        import tree_sitter_go as m
        return Parser(Language(m.language()))
    raise KeyError(lang)


@dataclass
class Symbol:
    name: str
    kind: str
    line: int
    container: str = ""   # enclosing class for methods
    signature: str = ""   # first line of the definition, for embedding + display


@dataclass
class FileEntry:
    mtime_ns: int
    size: int
    lang: str
    defs: list[Symbol]
    refs: dict[str, list[int]]   # identifier -> line numbers where it appears (not definitions)


def extract(source: bytes, lang: str) -> tuple[list[Symbol], dict[str, list[int]]]:
    """Walk the syntax tree once: collect definitions and every identifier occurrence."""
    tree = parser_for(lang).parse(source)
    defs: list[Symbol] = []
    refs: dict[str, list[int]] = {}
    def_name_ids: set[int] = set()
    kinds = DEFS[lang]
    lines = source.split(b"\n")

    # Iterative walk (deep files would hit Python's recursion limit).
    stack: list[tuple[Any, str]] = [(tree.root_node, "")]
    while stack:
        node, container = stack.pop()
        kind = kinds.get(node.type)
        child_container = container
        if kind:
            name_node = node.child_by_field_name("name")
            if name_node is not None:
                name = name_node.text.decode("utf-8", "replace")
                if lang == "python" and kind == "function" and container:
                    kind = "method"
                row = node.start_point[0]
                sig = lines[row].decode("utf-8", "replace").strip()[:200] if row < len(lines) else ""
                defs.append(Symbol(name, kind, row + 1, container, sig))
                def_name_ids.add(name_node.id)
                if kind in CLASS_KINDS or (lang == "go" and kind == "type"):
                    child_container = name
        elif node.type in IDENT_TYPES and node.id not in def_name_ids:
            text = node.text.decode("utf-8", "replace")
            if len(text) > 1:
                ln = node.start_point[0] + 1
                bucket = refs.setdefault(text, [])
                if not bucket or bucket[-1] != ln:
                    bucket.append(ln)
        for child in reversed(node.children):
            stack.append((child, child_container))
    return defs, refs


class CodeIndex:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.cache_path = self.root / ".forge" / "index" / "index.json.gz"
        self.files: dict[str, FileEntry] = {}
        self._defs: dict[str, list[tuple[str, Symbol]]] = {}
        self._refs: dict[str, list[tuple[str, int]]] = {}
        self._sem_rows: list[tuple[str, Symbol]] = []
        self._sem_matrix: np.ndarray | None = None
        self.embedder = HashingEmbedder()
        self._vec_cache: dict[str, np.ndarray] = {}  # symbol text -> vector (reused on updates)
        self._lock = threading.RLock()
        self._built = threading.Event()
        self._last_refresh = 0.0
        self.build_seconds = 0.0

    # ---- discovery -------------------------------------------------------------------------
    def _list_files(self) -> list[str]:
        try:
            out = subprocess.run(["git", "ls-files", "-co", "--exclude-standard", "-z"], cwd=self.root,
                                 capture_output=True, timeout=30)
            if out.returncode == 0:
                return [p for p in out.stdout.decode("utf-8", "replace").split("\0")
                        if p and Path(p).suffix in EXT and not set(Path(p).parts) & SKIP_DIRS]
        except (OSError, subprocess.SubprocessError):
            pass
        found = []
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            for f in filenames:
                if Path(f).suffix in EXT:
                    found.append(Path(dirpath, f).relative_to(self.root).as_posix())
        return found

    # ---- build / update --------------------------------------------------------------------
    def build(self, use_cache: bool = True) -> None:
        t0 = time.perf_counter()
        with self._lock:
            if use_cache:
                self._load_cache()
            current = set(self._list_files())
            for gone in set(self.files) - current:
                del self.files[gone]
            for rel in current:
                self._index_file(rel, only_if_changed=True)
            self._rebuild_lookups()
            self._save_cache()
            self._last_refresh = time.monotonic()
        self.build_seconds = time.perf_counter() - t0
        self._built.set()

    def build_in_background(self) -> threading.Thread:
        t = threading.Thread(target=self.build, daemon=True, name="forge-index")
        t.start()
        return t

    def _index_file(self, rel: str, only_if_changed: bool = False) -> bool:
        p = self.root / rel
        try:
            st = p.stat()
        except OSError:
            return self.files.pop(rel, None) is not None
        old = self.files.get(rel)
        if only_if_changed and old and old.mtime_ns == st.st_mtime_ns and old.size == st.st_size:
            return False
        if st.st_size > MAX_FILE_BYTES:
            return False
        lang = EXT[p.suffix]
        try:
            defs, refs = extract(p.read_bytes(), lang)
        except (OSError, ValueError):
            return False
        self.files[rel] = FileEntry(st.st_mtime_ns, st.st_size, lang, defs, refs)
        return True

    def update(self, paths: list[Path]) -> None:
        """Re-index specific files right after they change (called by Session.change_listeners)."""
        with self._lock:
            changed = False
            for path in paths:
                try:
                    rel = Path(path).resolve().relative_to(self.root).as_posix()
                except ValueError:
                    continue
                if Path(rel).suffix in EXT:
                    changed |= self._index_file(rel)
            if changed:
                self._rebuild_lookups()

    def refresh(self) -> None:
        """Pick up files changed outside FORGE's tools (stat only; parse only what changed)."""
        if time.monotonic() - self._last_refresh < REFRESH_S:
            return
        with self._lock:
            changed = False
            for rel in list(self.files):
                changed |= self._index_file(rel, only_if_changed=True)
            if changed:
                self._rebuild_lookups()
            self._last_refresh = time.monotonic()

    def _rebuild_lookups(self) -> None:
        defs: dict[str, list[tuple[str, Symbol]]] = {}
        refs: dict[str, list[tuple[str, int]]] = {}
        rows: list[tuple[str, Symbol]] = []
        for rel, entry in self.files.items():
            for s in entry.defs:
                defs.setdefault(s.name, []).append((rel, s))
                if s.container:
                    defs.setdefault(f"{s.container}.{s.name}", []).append((rel, s))
                rows.append((rel, s))
            for name, lines in entry.refs.items():
                refs.setdefault(name, []).extend((rel, ln) for ln in lines)
        self._defs, self._refs, self._sem_rows = defs, refs, rows
        # Embed only symbols we haven't seen before, so an incremental update costs ~nothing.
        texts = [self._sem_text(rel, s) for rel, s in rows]
        missing = [t for t in dict.fromkeys(texts) if t not in self._vec_cache]
        if missing:
            for t, v in zip(missing, self.embedder.embed(missing), strict=True):
                self._vec_cache[t] = v
        self._sem_matrix = (np.stack([self._vec_cache[t] for t in texts]) if texts
                            else np.zeros((0, self.embedder.dim), dtype=np.float32))

    @staticmethod
    def _sem_text(rel: str, s: Symbol) -> str:
        return f"{s.container} {s.name} {s.kind} {rel} {s.signature}"

    # ---- queries ---------------------------------------------------------------------------
    def _ready(self, timeout: float = 120) -> None:
        if not self._built.is_set():
            self._built.wait(timeout)
        self.refresh()

    def where_defined(self, symbol: str) -> list[SymbolHit]:
        self._ready()
        hits = self._defs.get(symbol, [])
        return [SymbolHit(s.name if not s.container else f"{s.container}.{s.name}", s.kind, rel,
                          s.line, "definition") for rel, s in hits]

    def where_used(self, symbol: str, limit: int = 500) -> list[SymbolHit]:
        self._ready()
        name = symbol.rsplit(".", 1)[-1]
        hits = self._refs.get(name, [])[:limit]
        return [SymbolHit(name, "reference", rel, ln, "reference") for rel, ln in hits]

    def semantic_search(self, query: str, k: int = 10) -> list[tuple[SymbolHit, float]]:
        self._ready()
        with self._lock:
            if not self._sem_rows or self._sem_matrix is None:
                return []
            q = self.embedder.embed([query])[0]
            scores = self._sem_matrix @ q
            top = np.argsort(-scores)[:k]
            return [(SymbolHit(s.name if not s.container else f"{s.container}.{s.name}", s.kind,
                               rel, s.line, "definition"), float(scores[i]))
                    for i in top if scores[i] > 0 for rel, s in [self._sem_rows[i]]]

    def stats(self) -> dict[str, Any]:
        return {"files": len(self.files), "symbols": len(self._sem_rows),
                "bytes": sum(e.size for e in self.files.values()),
                "build_seconds": round(self.build_seconds, 2)}

    # ---- persistence -----------------------------------------------------------------------
    def _save_cache(self) -> None:
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        data = {"version": INDEX_VERSION, "files": {
            rel: {"m": e.mtime_ns, "s": e.size, "l": e.lang, "d": [asdict(d) for d in e.defs], "r": e.refs}
            for rel, e in self.files.items()}}
        # unique temp name: two FORGE processes on the same repo must not clash
        tmp = self.cache_path.with_name(f".index-{os.getpid()}-{threading.get_ident()}.tmp")
        with gzip.open(tmp, "wt", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, self.cache_path)

    def _load_cache(self) -> None:
        try:
            with gzip.open(self.cache_path, "rt", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError, EOFError):
            return
        if data.get("version") != INDEX_VERSION:
            return
        self.files = {rel: FileEntry(v["m"], v["s"], v["l"], [Symbol(**d) for d in v["d"]], v["r"])
                      for rel, v in data["files"].items()}
