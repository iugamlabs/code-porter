"""验证原生工具的路径约束，测试不运行真实清理命令。"""
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from code_porter import cli, native_clean
from code_porter.cleaner import discover_clean_targets
from code_porter.scanner import default_scan_options


@pytest.fixture
def project(tmp_path: Path) -> Path:
    subprocess.run(["git", "init", str(tmp_path)], check=True, capture_output=True)
    (tmp_path / ".gitignore").write_text("/*\n")
    (tmp_path / "package.json").write_text("{}")
    subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=test", "-c", "user.email=test@example.org",
                    "commit", "--allow-empty", "-m", "init"], check=True, capture_output=True)
    return tmp_path


def test_protected_paths(project: Path) -> None:
    for name in (".artifacts/archive/movie/out", ".migration-backup/app/dist", ".temp/nuget/lib/1/build",
                 "custom/lib/1/build", "out", "dist"):
        (project / name).mkdir(parents=True)
    (project / "custom/lib/1/.nupkg.metadata").touch()
    (project / "out/video.mp4").touch()
    (project / "dist/draft.psd").touch()
    plan = discover_clean_targets([project], default_scan_options())
    assert {Path(t.path) for t in plan.targets} == {project / "dist", project / "out"}
    assert all(t.status == "skipped" for t in plan.targets)


def test_native_preview_and_mismatch(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = project / "uv-cache"
    (store / "archive-v0").mkdir(parents=True)
    (store / "CACHEDIR.TAG").touch()
    monkeypatch.setattr(native_clean.shutil, "which", lambda name: "/usr/bin/uv")
    monkeypatch.setattr(subprocess, "check_output", lambda args, **kw: str(store) if "cache" in args else b"")
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("unexpected deletion"))
    runner = CliRunner()
    args = ["clean", str(store), "--native", "uv"]
    result = runner.invoke(cli.app, args)
    assert result.exit_code == 0 and "uv cache prune" in result.output
    for flags in (["--apply", "--yes"], ["--apply", "--no-interactive"], ["-p", "all"], ["--json"]):
        assert runner.invoke(cli.app, args + flags).exit_code != 0
    monkeypatch.setattr(subprocess, "check_output", lambda args, **kw: "/wrong" if "cache" in args else b"")
    with pytest.raises(ValueError, match="不一致"):
        native_clean.native_clean("uv", store, execute=True)


def test_nuget_scope(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = project / ".temp/nuget"
    package = store / "example/1.0.0"
    package.mkdir(parents=True)
    for name in (".nupkg.metadata", "example.nuspec", "example.1.0.0.nupkg"):
        (package / name).touch()
    monkeypatch.setattr(native_clean.shutil, "which", lambda name: "/usr/bin/dotnet")
    monkeypatch.setattr(subprocess, "check_output", lambda args, **kw:
                        f"global-packages: {store}" if "locals" in args else b"")
    called = []
    monkeypatch.setattr(subprocess, "run", lambda args, **kw: called.append((args, kw["env"]["NUGET_PACKAGES"])))
    native_clean.native_clean("nuget-packages", store, execute=True)
    assert called == [(["/usr/bin/dotnet", "nuget", "locals", "global-packages", "--clear"], str(store))]
    (store / "notes.txt").touch()
    with pytest.raises(ValueError):
        native_clean.native_clean("nuget-packages", store, execute=True)
    assert len(called) == 1


def test_pick_only_selected(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ["dist", "out"]:
        (project / name).mkdir()
    monkeypatch.setattr(cli, "_is_interactive", lambda: True)
    monkeypatch.setattr(cli, "_pick_directories", lambda items: [t for t in items if t.name == "dist"])
    monkeypatch.setattr(cli, "_prompt_confirm_clean", lambda _: True)
    result = CliRunner().invoke(cli.app, ["clean", str(project), "--pick", "--apply"])
    assert result.exit_code == 0, result.output
    assert not (project / "dist").exists() and (project / "out").exists()


def test_alias_and_cancel(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = project / "uv-cache"
    store.mkdir()
    alias = project / "alias"
    alias.symlink_to(store, target_is_directory=True)
    result = CliRunner().invoke(cli.app, ["clean", str(alias), "--native", "uv"])
    assert result.exit_code != 0 and "真实缓存目录" in result.output
    calls = []

    def record(tool, path, *, execute=False):
        calls.append(execute)
        return ["uv", "cache", "prune"]

    monkeypatch.setattr(native_clean, "native_clean", record)
    monkeypatch.setattr(cli, "_is_interactive", lambda: True)
    result = CliRunner().invoke(cli.app, ["clean", str(store), "--native", "uv", "--apply"], input="n\n")
    assert result.exit_code == 0 and calls == [False]
