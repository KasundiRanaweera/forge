"""FR-09: FORGE.md hierarchy + /remember, tree-sitter symbol index, embeddings, incremental updates."""
import time

from forge.memory.code_index import CodeIndex, extract
from forge.memory.embeddings import HashingEmbedder, words
from forge.memory.forgemd import ProjectMemory
from forge.tools.code_search import CodeSearchTool
from forge.tools.file_tools import ReadTool


# ---- FORGE.md -----------------------------------------------------------------------------
def test_forgemd_hierarchy_order(ws, tmp_path):
    home = tmp_path / "home"
    (home / ".forge").mkdir(parents=True)
    (home / ".forge/FORGE.md").write_text("global: use British spelling")
    (ws / "FORGE.md").write_text("repo: run tests with pytest -q")
    (ws / "src/FORGE.md").write_text("src: no print statements")
    text = ProjectMemory(ws, home).load(cwd=ws / "src")
    assert text.index("global") < text.index("repo:") < text.index("src:")


def test_remember_scopes(ws, tmp_path):
    m = ProjectMemory(ws, tmp_path / "home")
    m.remember("prefer   pathlib over os.path")
    m.remember("my editor is vim", "local")
    m.remember("always be brief", "user")
    assert "- prefer pathlib over os.path" in (ws / "FORGE.md").read_text()
    assert "## Remembered" in (ws / "FORGE.md").read_text()
    assert "vim" in (ws / "FORGE.local.md").read_text()
    assert "brief" in (tmp_path / "home/.forge/FORGE.md").read_text()
    assert "pathlib" in m.load()


async def test_subfolder_notes_attached_on_first_read(ctx, ws):
    (ws / "src/FORGE.md").write_text("src rule: keep functions pure")
    ctx.session.memory = ProjectMemory(ws, ws / "nohome")
    first = await ReadTool().run({"file_path": "src/app.py"}, ctx, "1")
    second = await ReadTool().run({"file_path": "src/app.py"}, ctx, "2")
    assert "keep functions pure" in first.content and "keep functions pure" not in second.content


async def test_remember_through_agent_updates_system_prompt(make_agent):
    from forge.llm.fake import ScriptedProvider
    agent, _ = make_agent(ScriptedProvider([]))
    agent.remember("tabs are forbidden")
    assert "tabs are forbidden" in agent.loop.system_prompt()


# ---- extraction per language --------------------------------------------------------------
def test_python_defs_and_refs():
    src = b"class Cart:\n    def total(self):\n        return helper(self.items)\n\ndef helper(x):\n    return sum(x)\n"
    defs, refs = extract(src, "python")
    assert [(d.name, d.kind, d.line, d.container) for d in defs] == [
        ("Cart", "class", 1, ""), ("total", "method", 2, "Cart"), ("helper", "function", 5, "")]
    assert refs["helper"] == [3] and "Cart" not in refs


def test_js_ts_go():
    js, _ = extract(b"class A { run() {} }\nfunction go() {}\n", "javascript")
    assert {(d.name, d.kind) for d in js} == {("A", "class"), ("run", "method"), ("go", "function")}
    ts, _ = extract(b"interface User { id: number }\ntype Id = string\nenum E { X }\n", "typescript")
    assert {d.kind for d in ts} == {"interface", "type", "enum"}
    tsx, _ = extract(b"export function App() { return <div/> }\n", "tsx")
    assert tsx[0].name == "App"
    go, refs = extract(b"package m\ntype S struct{}\nfunc (s S) Do() { Help() }\nfunc Help() {}\n", "go")
    assert {(d.name, d.kind) for d in go} == {("S", "type"), ("Do", "method"), ("Help", "function")}
    assert refs["Help"] == [3]


# ---- index --------------------------------------------------------------------------------
def build(ws):
    (ws / "src/cart.py").write_text("from app import add\n\nclass Cart:\n    def total(self):\n        return add(1, 2)\n")
    (ws / "web").mkdir()
    (ws / "web/ui.ts").write_text("export function renderCart(): void { add(1) }\n")
    idx = CodeIndex(ws)
    idx.build()
    return idx


def test_where_defined_and_used(ws):
    idx = build(ws)
    assert [(h.path, h.line) for h in idx.where_defined("add")] == [("src/app.py", 1)]
    used = {(h.path, h.line) for h in idx.where_used("add")}
    assert used == {("src/cart.py", 1), ("src/cart.py", 5), ("web/ui.ts", 1)}
    assert idx.where_defined("Cart.total")[0].kind == "method"


def test_incremental_update_and_refresh(ws, monkeypatch):
    idx = build(ws)
    (ws / "src/new.py").write_text("def brand_new():\n    pass\n")
    idx.update([ws / "src/new.py"])                       # FORGE's own edit -> immediate
    assert idx.where_defined("brand_new")
    (ws / "src/app.py").write_text("def plus(a, b):\n    return a + b\n")  # edited outside FORGE
    monkeypatch.setattr("forge.memory.code_index.REFRESH_S", 0)
    assert idx.where_defined("plus") and not idx.where_defined("add")


def test_index_cache_is_reused(ws):
    build(ws)
    idx2 = CodeIndex(ws)
    idx2._load_cache()
    assert "src/cart.py" in idx2.files


def test_semantic_search():
    assert words("parseHTTPResponse_v2") == ["parse", "http", "response", "v", "2"]
    e = HashingEmbedder()
    v = e.embed(["load config file", "ConfigLoader.load_file", "render shopping cart"])
    assert v[0] @ v[1] > v[0] @ v[2]


def test_semantic_search_in_index(ws):
    idx = build(ws)
    top = idx.semantic_search("render the cart in the ui", 3)
    assert top[0][0].name == "renderCart"


def test_query_speed(tmp_path):
    root = tmp_path / "big"
    for i in range(200):  # ~20k lines
        d = root / f"p{i // 20}"
        d.mkdir(parents=True, exist_ok=True)
        body = "".join(f"def f{i}_{j}(x):\n    return g{j}(x) + f{i}_{(j + 1) % 50}(x)\n\n" for j in range(33))
        (d / f"m{i}.py").write_text(body)
    idx = CodeIndex(root)
    idx.build(use_cache=False)
    t = time.perf_counter()
    for j in range(50):
        idx.where_defined(f"f7_{j % 33}")
        idx.where_used(f"g{j % 33}")
        idx.semantic_search("return value of g", 5)
    assert (time.perf_counter() - t) / 150 < 0.3  # FR-09: < 300 ms per query (actually ~ms)


async def test_codesearch_tool(ws, ctx):
    tool = CodeSearchTool(build(ws))
    r = await tool.run({"query": "add"}, ctx, "1")
    assert "Definitions of add (1)" in r.content and "src/app.py:1" in r.content and "web/ui.ts:1" in r.content
    r = await tool.run({"query": "shopping cart rendering"}, ctx, "2")
    assert "renderCart" in r.content
    r = await tool.run({"query": "Cart.total", "mode": "definition"}, ctx, "3")
    assert "method Cart.total" in r.content
