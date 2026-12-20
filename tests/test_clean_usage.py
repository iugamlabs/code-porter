"""仅用临时项目和短生命周期子进程验证空间估算、筛选与删除前保护。"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from code_porter.cleaner import apply_clean_targets, discover_clean_targets, summarize_targets
from code_porter.clean_process import activity
from code_porter.scanner import default_scan_options


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "package.json").write_text("{}")
    for name in ("dist", ".next"):
        (tmp_path / name).mkdir()
    return tmp_path


def plan(root: Path):
    return discover_clean_targets([root], default_scan_options())


def allocated(path: Path) -> int:
    info = path.stat()
    return info.st_blocks * 512 if hasattr(info, "st_blocks") else (0 if path.is_dir() else info.st_size)


def test_hardlinks_across_profiles(project: Path) -> None:
    source = project / "dist/file"
    source.write_bytes(b"x" * 3000)
    (project / ".next/link").hardlink_to(source)
    size = allocated(source)
    directories = sum(allocated(project / d) for d in ("dist", ".next"))
    result = plan(project)
    payload = json.loads(json.dumps(result.to_dict()))
    assert payload["summary"]["pending_bytes"] == 6000
    assert payload["summary"]["pending_usage"]["unique_bytes"] == size + directories
    assert payload["summary"]["pending_usage"]["reclaimable_bytes"] == size + directories
    assert all(row["standalone_reclaimable_bytes"] == allocated(Path(row["path"])) for row in payload["targets"])
    one = result.filter_profiles(["build"]).to_dict()["summary"]["pending_usage"]
    assert one["reclaimable_bytes"] == allocated(project / "dist") and one["retained_bytes"] == size
    # 首次 unlink 引起的 ctime 变化不能让同批的另一个链接被误判为用户编辑。
    apply_clean_targets(result.targets)
    assert [t.status for t in result.targets] == ["deleted", "deleted"]
    assert summarize_targets(result.targets)["deleted_usage"]["reclaimable_bytes"] == size + directories


def test_external_links_and_skipped_directory(project: Path) -> None:
    source = project / "keep"
    source.write_bytes(b"x" * 8192)
    (project / "dist/copy").hardlink_to(source)
    (project / "dist/other").hardlink_to(source)
    (project / ".next/.env").touch()
    (project / ".next/second").hardlink_to(source)
    result = plan(project)
    usage = result.to_dict()["summary"]["pending_usage"]
    assert usage["unique_bytes"] == allocated(source) + allocated(project / "dist")
    assert usage["reclaimable_bytes"] == allocated(project / "dist")
    apply_clean_targets(result.targets)
    assert source.exists() and (project / ".next/second").exists()


@pytest.mark.skipif(sys.platform != "linux", reason="Linux /proc")
@pytest.mark.parametrize("mode", ["cwd", "fd", "map"])
def test_process_started_after_preview(project: Path, mode: str) -> None:
    target = project / "dist"
    data = target / "asset"
    data.write_bytes(b"x" * 1024)
    before = plan(project).filter_profiles(["build"])
    assert before.targets[0].status == "pending"
    script = """
import os, sys, mmap
if sys.argv[1] == 'cwd':
    os.chdir(os.path.dirname(sys.argv[2]))
else:
    stream = open(sys.argv[2], 'rb')
    if sys.argv[1] == 'map':
        mapping = mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ)
        stream.close()
print('ready', flush=True)
sys.stdin.read()
"""
    with subprocess.Popen([sys.executable, "-c", script, mode, str(data)],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
        try:
            assert child.stdout.readline() == b"ready\n"
            assert str(child.pid) in activity([project]).reason(target)
            current = plan(project).filter_profiles(["build"]).targets[0]
            assert current.status == "skipped" and str(child.pid) in current.detail
            apply_clean_targets(before.targets)
            assert before.targets[0].status == "skipped" and data.exists()
        finally:
            child.communicate(timeout=5)
    assert plan(project).filter_profiles(["build"]).targets[0].status == "pending"


def test_external_link_added_after_preview(project: Path) -> None:
    source = project / "dist/file"
    source.write_bytes(b"data")
    (project / "first").hardlink_to(source)
    before = plan(project).filter_profiles(["build"])
    (project / "second").hardlink_to(source)
    apply_clean_targets(before.targets)
    assert before.targets[0].status == "skipped" and source.exists()


@pytest.mark.skipif(sys.platform != "linux", reason="Linux /proc")
def test_runtime_protects_sibling_outputs(project: Path) -> None:
    web = project / "web"
    web.mkdir()
    with subprocess.Popen([sys.executable, "-c", "import sys; print('ok',flush=True); sys.stdin.read()"],
                          cwd=web, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
        try:
            assert child.stdout.readline() == b"ok\n"
            result = plan(project)
            assert result.process_check == "visible-linux-proc"
            assert len(result.targets) == 2
            assert all(t.status == "skipped" and str(child.pid) in t.detail for t in result.targets)
        finally:
            child.communicate(timeout=5)
