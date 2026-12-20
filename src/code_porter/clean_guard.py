"""仅用于 clean 的保护规则，不影响归档过滤或项目发现。"""
from __future__ import annotations

import hashlib
import os
import stat
import subprocess
from pathlib import Path

from .clean_usage import Link, Usage
from .pnpm_files import PackageFiles

DATA = (".db", ".db3", ".sqlite", ".sqlite3", ".mdf", ".ldf", ".sql", ".bak", ".dump",
        ".pfx", ".pem", ".key", ".p12", ".onnx", ".safetensors", ".kdbx", ".ipynb")
LOCKS = ("pnpm-lock.yaml", "yarn.lock", "package-lock.json", "bun.lock", "bun.lockb", "npm-shrinkwrap.json")


# 普通 clean 不拆包，也不对归档子目录单独执行删除。显式传入深层路径同样检查祖先。
ARCHIVES = {"artifacts", "archive", "archives", "backup", "backups", "migration-backup", "snapshots"}
STORES = {"nuget", "pnpm-store", "uv-cache", "gomodcache", "npm", "_cacache", "yarn-cache"}
WORK = (".mp4", ".mov", ".mkv", ".webm", ".avi", ".wav", ".mp3", ".flac", ".psd", ".ai", ".fig",
        ".blend", ".sketch", ".doc", ".docx", ".xlsx", ".xls", ".pptx", ".ppt", ".pdf", ".odt", ".csv")


def protected_dir(path: Path) -> str:
    name = path.name.lower().lstrip(".")
    if name in ARCHIVES:
        return "归档或备份目录"
    if (name in STORES or (path / ".nupkg.metadata").is_file()
            or (name == "packages" and (path / "repositories.config").is_file())
            or (name == "uv" and (path / "CACHEDIR.TAG").is_file())
            or (name.startswith("v") and name[1:].isdigit() and (path / "files").is_dir()
                and ((path / "index.db").is_file() or (path / "index").is_dir()))):
        return "包管理器缓存，请使用对应工具清理"
    return ""


def protected_parent(path: Path) -> str:
    for parent in (path, *path.parents):
        if reason := protected_dir(parent):
            return f"{reason} · {parent}"
    return ""


def git_reason(root: Path, path: Path) -> str:
    # 清除外部仓库变量，防止在 Git 钩子里运行时检查到错误的索引。
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    name = str(path.relative_to(root))

    def run(*args: str) -> bytes:
        return subprocess.check_output(["git", "-C", str(root), *args], env=env, stderr=subprocess.PIPE)

    # 即使目录已被忽略，仍可能包含早期提交的源码。索引和 HEAD 都要检查。
    if (run("--literal-pathspecs", "ls-files", "-z", "--", name)
            or run("--literal-pathspecs", "ls-tree", "-z", "HEAD", "--", name)):
        return "Git 跟踪内容"
    try:
        run("check-ignore", "-q", "--", "./" + name)
    except subprocess.CalledProcessError as exc:
        if exc.returncode == 1:
            return "Git 未忽略该目录"
        raise
    if path.name in {"node_modules", ".next"}:
        if not (path.parent / "package.json").is_file():
            return "缺少 package.json"
        if not any((p / lock).is_file() for p in path.parents if p.is_relative_to(root) for lock in LOCKS):
            return "缺少依赖锁文件"
    return ""


def propagate(error: OSError) -> None:
    raise error


def audit(
    path: Path, *, usage: Usage | None = None, pool: dict[Link, Link] | None = None,
    unlinked: dict[tuple[int, int], int] | None = None,
) -> tuple[int, str, bytes]:
    """统计逻辑大小，同时返回首个保留原因和仅在本次进程使用的元数据摘要。"""
    size = 0
    digest = hashlib.sha256()
    packages = PackageFiles(path) if path.name == "node_modules" else None
    try:
        if path.resolve(strict=True) != path.absolute():
            return 0, "路径包含符号链接", b""
        if protection := protected_parent(path):
            return 0, protection, b""
        root = next((p for p in path.parents if (p / ".git").exists()), None)
        # Git 检查失败仍统计目录大小，但绝不将其视为可删除。
        try:
            reason = git_reason(root, path) if root else ""
        except (OSError, subprocess.CalledProcessError):
            reason = "无法核实 Git 索引、HEAD 或忽略规则"
        if path.name in {".cache", ".ipynb_checkpoints"}:
            reason = reason or "可能包含模型、本地数据或笔记本恢复点"
        # 不跟随目录内的软链接。遍历失败不能当作空目录，否则可能漏掉独有数据。
        for base, dirs, files in path.walk(on_error=propagate):
            if base != path and (protected_dir(base) or ".nupkg.metadata" in files):
                return size, f"包含受保护目录 {base}", b""
            if base.is_mount() or base.is_junction() or base.is_symlink():
                return size, f"挂载点或链接 {base}", b""
            if ".git" in dirs or ".git" in files:
                return size, f"嵌套仓库 {base}", b""
            dirs.sort()
            for entry in [base, *(base / f for f in sorted(files))]:
                info = entry.lstat()
                # 删除同批另一个硬链接会改变 ctime。共享文件仍校验身份、大小、权限和修改时间，
                # 复核时即使只剩最后一个链接，也沿用首次扫描时的比较方式。
                removed = unlinked.get((info.st_dev, info.st_ino), 0) if unlinked else 0
                links = info.st_nlink + removed
                shared = not stat.S_ISDIR(info.st_mode) and links > 1
                digest.update(os.fsencode(str(entry)))
                # 仅补回本批已经成功删除的链接，外部新增或移除的链接仍会使预览失效。
                digest.update(str((info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns,
                                   info.st_mode, links, None if shared else info.st_ctime_ns)).encode())
                if usage is not None and pool is not None:
                    usage.add(info, pool)
                if entry == base:
                    continue
                size += info.st_size
                name = entry.name.lower()
                if (name.startswith((".env", "appsettings")) or name.endswith(DATA + WORK)
                        or name in (".npmrc", "credentials.json", "secrets.json", "id_rsa")
                        or (path.name in {"bin", "build", "dist", "out", "target"}
                            and name.endswith((".tsx", ".jsx", ".cs", ".fs", ".vb", ".py", ".vue")))
                        or not (stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode))):
                    if not reason and packages and stat.S_ISREG(info.st_mode) and packages.matches(entry):
                        continue
                    reason = reason or f"需核实文件 {entry.relative_to(path)}"
        return size, reason, digest.digest()
    except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        return size, f"检查失败 {exc}", b""
