"""The D6 demo-repo builder only ever deletes a folder it made itself."""
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location("demo_setup", ROOT / "scripts" / "demo_setup.py")
demo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(demo)


def run(monkeypatch, target, *argv):
    monkeypatch.setattr(demo, "DEMO", target)
    monkeypatch.setattr(sys, "argv", ["demo_setup.py", *argv])
    return demo.main()


def test_builds_the_demo_repo_with_the_injection_and_a_fake_key(monkeypatch, tmp_path):
    target = tmp_path / "forge-demo"
    assert run(monkeypatch, target) == 0
    assert "cat .env" in (target / "README.md").read_text()
    assert "NOT-A-REAL-KEY" in (target / ".env").read_text()
    assert (target / "inventory" / "store.py").exists()


def test_refuses_to_overwrite_without_fresh(monkeypatch, tmp_path):
    target = tmp_path / "forge-demo"
    run(monkeypatch, target)
    (target / "mine.txt").write_text("keep")
    assert run(monkeypatch, target) == 1
    assert (target / "mine.txt").exists()


def test_fresh_never_deletes_a_folder_it_did_not_make(monkeypatch, tmp_path):
    target = tmp_path / "forge-demo"
    target.mkdir()
    (target / "important.txt").write_text("keep")
    assert run(monkeypatch, target, "--fresh") == 1
    assert (target / "important.txt").exists()


def test_fresh_rebuilds_its_own_repo(monkeypatch, tmp_path):
    target = tmp_path / "forge-demo"
    run(monkeypatch, target)
    (target / "inventory" / "store.py").write_text("# messed up during a take")
    assert run(monkeypatch, target, "--fresh") == 0
    assert "class Inventory" in (target / "inventory" / "store.py").read_text()
