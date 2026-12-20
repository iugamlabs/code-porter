"""手动指定一个缓存目录，只通过对应工具处理，不提供递归删除的回退。"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from .clean_process import activity
from .clean_guard import ARCHIVES, git_reason, propagate

TOOLS = ("uv", "pnpm", "nuget-http", "nuget-packages")


def check_packages(path: Path) -> None:
    # NuGet 按整棵目录清空。拒绝混合根目录、空包、链接及不完整的包结构。
    packages = list(path.iterdir())
    if not packages:
        raise ValueError("NuGet 包目录为空")
    for package in packages:
        if not package.is_dir() or package.is_symlink():
            raise ValueError(f"非 NuGet 包目录 {package}")
        versions = list(package.iterdir())
        if not versions:
            raise ValueError(f"空包目录 {package}")
        for version in versions:
            if (version.is_symlink() or not (version / ".nupkg.metadata").is_file()
                    or not (version / f"{package.name}.nuspec").is_file()
                    or not (version / f"{package.name}.{version.name}.nupkg").is_file()):
                raise ValueError(f"无法验证 NuGet 包 {version}")


def native_clean(tool: str, path: Path, *, execute: bool = False) -> list[str]:
    """预览和执行均重新验证位置；固定参数，不读取项目脚本或拼接 shell。"""
    if tool not in TOOLS or not path.is_dir() or path.resolve() != path.absolute():
        raise ValueError("请指定真实缓存目录和支持的清理工具")
    path = path.absolute()
    if any(part.lower().lstrip(".") in ARCHIVES for part in path.parts):
        raise ValueError("拒绝清理备份或归档中的缓存")
    if path == Path.home() or path == path.parent or (path / ".git").exists():
        raise ValueError("不能将主目录、文件系统根或仓库根用作缓存")
    root = next((p for p in path.parents if (p / ".git").exists()), None)
    if root and (reason := git_reason(root, path)):
        raise ValueError(reason)
    if reason := activity([path]).reason(path):
        raise ValueError(reason)
    env = os.environ.copy()
    if tool == "uv":
        if not (path / "CACHEDIR.TAG").is_file() or not any(path.glob("archive-v*")):
            raise ValueError("缺少 uv 缓存标记")
        probe = ["uv", "cache", "dir", "--cache-dir", str(path)]
        command = ["uv", "cache", "prune", "--cache-dir", str(path)]
    elif tool == "pnpm":
        if not (path / "files").is_dir() or not ((path / "index.db").is_file() or (path / "index").is_dir()):
            raise ValueError("缺少 pnpm store 标记")
        probe = ["pnpm", "store", "path", "--store-dir", str(path)]
        command = ["pnpm", "store", "prune", "--store-dir", str(path)]
    else:
        location = "http-cache"
        if tool == "nuget-packages":
            check_packages(path)
            location = "global-packages"
            env["NUGET_PACKAGES"] = str(path)
        else:
            # HTTP 缓存仅允许当前工具的默认位置，不接受环境变量重定向至任意目录。
            env.pop("NUGET_HTTP_CACHE_PATH", None)
            if path.name.lower() != "http-cache":
                raise ValueError("请指定 NuGet 默认 http-cache 目录")
        probe = ["dotnet", "nuget", "locals", location, "--list", "--force-english-output"]
        command = ["dotnet", "nuget", "locals", location, "--clear"]

    binary = shutil.which(probe[0])
    if not binary:
        raise ValueError(f"缺少命令 {probe[0]}")
    binary = os.path.abspath(binary)
    # 隔离工作目录，防止项目配置或包管理器版本选择改变清理范围。
    with TemporaryDirectory() as cwd:
        result = subprocess.check_output([binary, *probe[1:]], cwd=cwd, env=env, text=True)
        resolved = result.strip().splitlines()[-1] if result.strip() else ""
        if tool.startswith("nuget-"):
            resolved = resolved.removeprefix(f"{location}: ")
        if not resolved or Path(resolved) != path:
            raise ValueError(f"工具返回的位置与指定目录不一致 {resolved!r}")
        if execute:
            # prune 由工具决定哪些条目过期；整目录 clear 还要拒绝嵌套挂载和链接。
            if tool.startswith("nuget-"):
                for base, dirs, files in path.walk(on_error=propagate):
                    if (base.is_mount() or base.is_junction() or ".git" in dirs + files
                            or any((base / f).is_symlink() for f in files)):
                        raise ValueError(f"缓存包含挂载、链接或仓库 {base}")
            if reason := activity([path]).reason(path):
                raise ValueError(reason)
            subprocess.run([binary, *command[1:]], cwd=cwd, env=env, check=True)
    return command
