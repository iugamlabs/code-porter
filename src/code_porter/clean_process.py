"""Linux 进程占用检查。只看系统公开的路径与进程名，不读取参数和环境变量。"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

# 开发服务的依赖可能已经读入内存、文件句柄已关闭。工作目录用于补充直接占用。
RUNTIMES = {"node", "node-mainthread", "pnpm", "npm", "bun", "bunx", "deno", "dotnet", "vite",
            "next-server", "next", "uvicorn", "gunicorn", "gradle", "cargo", "java"}


@dataclass
class Activity:
    paths: dict[Path, str] = field(default_factory=dict)
    projects: dict[Path, str] = field(default_factory=dict)
    available: bool = False

    def reason(self, target: Path, project: Path | None = None) -> str:
        if owner := self.paths.get(target):
            return f"进程占用 {owner}"
        if project and (owner := self.projects.get(project)):
            return f"项目内有运行进程 {owner}"
        return ""


def read_link(path: Path | str) -> str:
    try:
        return os.readlink(path)
    except OSError:
        # 其他用户的句柄不可读，进程也可能在枚举期间退出。
        return ""


def activity(roots: list[Path]) -> Activity:
    result = Activity()
    if not sys.platform.startswith("linux"):
        return result
    try:
        processes = list(Path("/proc").iterdir())
    except OSError:
        return result
    result.available = Path("/proc/self/fd").is_dir()
    scopes = {str(root.absolute()).rstrip("/") + "/" for root in roots}
    prefixes = tuple(scopes)
    encoded = tuple(os.fsencode(s) for s in scopes)

    def record(raw: str, owner: str, *, runtime: bool = False) -> None:
        if not raw.startswith("/") or not (raw + "/").startswith(prefixes):
            return
        path = Path(raw)
        # 为目录的每一级祖先建索引，避免对上千个候选反复遍历所有进程。
        for parent in (path, *path.parents):
            result.paths.setdefault(parent, owner)
            if runtime:
                result.projects.setdefault(parent, owner)

    for proc in processes:
        if not proc.name.isdigit():
            continue
        try:
            name = (proc / "comm").read_text(errors="replace").strip()
        except OSError:
            continue
        owner = f"{name} (PID {proc.name})"
        if int(proc.name) == os.getpid():
            record(os.getcwd(), owner)
            continue
        runtime = name.lower().split(" ")[0] in RUNTIMES or name.startswith(("next-server", "python"))
        record(read_link(proc / "cwd"), owner, runtime=runtime)
        record(read_link(proc / "exe"), owner)
        try:
            folder = str(proc / "fd") + "/"
            for fd in os.listdir(folder):
                record(read_link(folder + fd), owner)
        except OSError:
            pass
        # 动态库、内存映射文件可能早已关闭 fd，但仍在使用。
        try:
            # 先用字节串筛掉无关进程，避免逐行解码整台机器的所有映射。
            maps = (proc / "maps").read_bytes()
            if any(prefix in maps for prefix in encoded):
                for line in maps.splitlines():
                    start = line.find(b"/")
                    if start >= 0 and line.startswith(encoded, start):
                        record(os.fsdecode(line[start:]), owner)
        except OSError:
            pass
    return result
