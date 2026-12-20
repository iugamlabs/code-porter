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


@pytest.mark.parametrize("layout", ["v3", "v10"])
def test_pnpm_original_and_local_changes(repo: Path, monkeypatch: pytest.MonkeyPatch, layout: str) -> None:
    """包索引能证明依赖自带文件，但不能为后来加入的同名文件背书。"""
    import base64
    import hashlib

    home = repo / "pnpm-home"
    monkeypatch.setenv("PNPM_HOME", str(home))
    modules = repo / "node_modules"
    virtual = modules / ".pnpm"
    package = virtual / "demo@1.0.0/node_modules/demo"
    package.mkdir(parents=True)
    entry = package / ".env"
    entry.write_bytes(b"example")
    archive = hashlib.sha512(b"archive").digest()
    integrity = base64.b64encode(archive).decode()
    (virtual / "lock.yaml").write_text(
        f"packages:\n  demo@1.0.0:\n    resolution: {{integrity: sha512-{integrity}}}\n"
    )
    key = archive.hex()
    index = home / "store" / (
        f"v3/files/{key[:2]}/{key[2:]}-index.json" if layout == "v3"
        else f"v10/index/{key[:2]}/{key[2:64]}-demo@1.0.0.json"
    )
    index.parent.mkdir(parents=True)
    digest = base64.b64encode(hashlib.sha512(entry.read_bytes()).digest()).decode()
    metadata = {"name": "demo", "version": "1.0.0",
                "files": {".env": {"size": 7, "integrity": "sha512-" + digest}}}

    def scan():
        plan = discover_clean_targets([repo], default_scan_options())
        return next(t for t in plan.targets if t.name == "node_modules")

    assert scan().status == "skipped"
    index.write_text(json.dumps(metadata))
    other = package / "local/.env"
    other.parent.mkdir()
    other.write_bytes(entry.read_bytes())
    assert "local" in scan().detail
    other.unlink()
    # 即使 store 和依赖共用 inode，也要核对索引中记录的原始内容。
    mirror = home / "mirror"
    mirror.hardlink_to(entry)
    before = scan()
    assert before.status == "pending"
    mirror.write_bytes(b"changed")
    assert scan().status == "skipped"
    apply_clean_targets([before])
    assert before.status == "skipped" and entry.exists()
    entry.write_bytes(b"example")
    (modules / ".env").write_bytes(b"example")
    assert scan().status == "skipped"
    (modules / ".env").unlink()
    index.write_text(json.dumps({**metadata, "version": "2.0.0"}))
    assert scan().status == "skipped"


def test_pnpm_v11_scoped_peer_media(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """模拟 scope、多个 peer 版本及 v11 的共享记录，避免按最后一个 @ 获取错误版本。"""
    import base64
    import hashlib
    import sqlite3
    from contextlib import closing

    home = repo / "pnpm-home"
    monkeypatch.setenv("PNPM_HOME", str(home))
    modules = repo / "node_modules"
    virtual = modules / ".pnpm"
    package = virtual / "@demo+audio@1.0.0_zod@4.6.5_react@19.0.0/node_modules/@demo/audio"
    package.mkdir(parents=True)
    entry = package / "test.mp3"
    entry.write_bytes(b"sample")
    integrity = base64.b64encode(hashlib.sha512(b"archive").digest()).decode()
    (virtual / "lock.yaml").write_text(
        f"packages:\n  '@demo/audio@1.0.0':\n    resolution: {{integrity: sha512-{integrity}}}\n"
    )
    index = home / "store/v11/index.db"
    index.parent.mkdir(parents=True)
    key = f"sha512-{integrity}\t@demo/audio@1.0.0"
    digest = hashlib.sha512(b"sample").hexdigest().encode()
    values = b"\xcb" + bytes(8) + b"\xd9\x80" + digest + b"\xcd\x01\xa4\x06"
    record = (b"\xa6sha512\x82\xa5a.txt\xd4rG\x94\xa9checkedAt\xa6digest\xa4mode\xa4size"
              + values + b"\xa8test.mp3G" + values)

    def scan():
        plan = discover_clean_targets([repo], default_scan_options())
        return next(t for t in plan.targets if t.name == "node_modules")

    with closing(sqlite3.connect(index)) as db:
        db.execute("CREATE TABLE package_index(key TEXT PRIMARY KEY, data BLOB)")
        db.execute("INSERT INTO package_index VALUES (?, ?)", (key, record))
        db.commit()
        before = scan()
        assert before.status == "pending"
        entry.write_bytes(b"edited")
        apply_clean_targets([before])
        assert before.status == "skipped" and entry.exists()
        entry.write_bytes(b"sample")
        for bad in (record[:-1], record + b"extra", record.replace(b"test.mp3", b"demo.mp3")):
            db.execute("UPDATE package_index SET data=?", (bad,))
            db.commit()
            assert scan().status == "skipped"
