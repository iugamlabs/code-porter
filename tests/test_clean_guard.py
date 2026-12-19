"""只在 pytest 临时目录验证清理，不接触真实项目。"""
import json
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from code_porter.cleaner import apply_clean_targets, discover_clean_targets
from code_porter.cli import app
from code_porter.scanner import default_scan_options


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True)

    git("init")
    (tmp_path / "package.json").write_text("{}")
    (tmp_path / "bun.lock").touch()
    (tmp_path / "build").mkdir()
    (tmp_path / "build/page.tsx").touch()
    git("add", ".")
    git("-c", "user.name=test", "-c", "user.email=test@example.org", "commit", "-m", "init")
    (tmp_path / ".gitignore").write_text("build/\nnode_modules/\n.next/\n")
    (tmp_path / "node_modules").mkdir()
    return tmp_path


def test_existing_clean_preview_and_apply(repo: Path) -> None:
    (repo / ".next").mkdir()
    (repo / ".next/.env").touch()
    (repo / "dist").mkdir()
    (repo / "dist/local.txt").touch()
    args = ["clean", str(repo), "--json", "-p", "all"]
    runner = CliRunner()
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    items = {r["name"]: r for r in json.loads(result.output)["targets"]}
    assert "跟踪" in items["build"]["detail"]
    assert ".env" in items[".next"]["detail"]
    assert "未忽略" in items["dist"]["detail"]
    assert items["node_modules"]["status"] == "pending"
    result = runner.invoke(app, [*args, "--apply", "--yes"])
    assert result.exit_code == 0, result.output
    assert not (repo / "node_modules").exists()
    for file in ("build/page.tsx", ".next/.env", "dist/local.txt"):
        assert (repo / file).exists()


@pytest.mark.parametrize("change", ["file", "lock", "git", "nested"])
def test_recheck(repo: Path, change: str) -> None:
    directory = repo / "node_modules"
    plan = discover_clean_targets([repo], default_scan_options())
    item = next(t for t in plan.targets if t.name == "node_modules")
    assert item.status == "pending"
    if change == "lock":
        (repo / "bun.lock").unlink()
    elif change == "git":
        (repo / ".gitignore").unlink()
    elif change == "nested":
        (directory / ".git").mkdir()
    else:
        (directory / "new.txt").touch()
    apply_clean_targets([item])
    assert item.status == "skipped" and directory.exists()


def test_unborn_git_keeps_size_and_skips(tmp_path: Path) -> None:
    subprocess.run(["git", "init", str(tmp_path)], check=True, capture_output=True)
    (tmp_path / "package.json").write_text("{}")
    directory = tmp_path / "dist"
    directory.mkdir()
    (directory / "file").write_bytes(b"data")
    plan = discover_clean_targets([tmp_path], default_scan_options())
    item = next(t for t in plan.targets if t.name == "dist")
    assert item.size_bytes == 4 and item.status == "skipped"
    assert plan.to_dict()["summary"]["pending_bytes"] == 0
