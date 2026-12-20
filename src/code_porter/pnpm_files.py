"""仅为 pnpm 虚拟仓库中可核实的包文件消除文件名误报。"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import sqlite3
from contextlib import closing
from io import BytesIO
from pathlib import Path

# 只识别 pnpm 生成的标准 registry 条目。自定义 tarball、工作区包及未知格式保持保护。
PACKAGE = re.compile(
    r"^  '?((?:@[\w.-]+/)?[\w.-]+)@([0-9][\w.+-]*)'?:\n"
    r"    resolution: \{integrity: sha512-([A-Za-z0-9+/]{86}==)\}$",
    re.MULTILINE,
)


def store_root() -> Path:
    # 不信任项目 .modules.yaml 提供的任意绝对路径，只查询用户自己的标准 store。
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    return Path(os.environ.get("PNPM_HOME") or data / "pnpm") / "store"


def _v11_digest(store: Path, key: str, relative: str, size: int) -> str | None:
    """只读查询 pnpm 11 的 SQLite 索引。仅接受已识别的 msgpackr 文件表结构。"""
    index = store / "v11/index.db"
    if not index.is_file() or index.is_symlink():
        return None
    # 不创建数据库或旁路文件。存在未合并的 WAL 时不信任旧快照。
    if index.with_name("index.db-wal").exists():
        return None
    with closing(sqlite3.connect(index.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        row = db.execute("SELECT data FROM package_index WHERE key = ?", (key,)).fetchone()
    if not row or not isinstance(row[0], bytes):
        return None
    # files 是记录最后一项。逐条读取路径及元数据并要求完整消费，不能在二进制中搜索文件名放行。
    marker = b"\xa6sha512"
    if row[0].count(marker) != 1:
        return None
    stream = BytesIO(row[0].partition(marker)[2])

    def take(n: int) -> bytes:
        value = stream.read(n)
        if len(value) != n:
            raise ValueError("不完整的 pnpm 文件表")
        return value

    def length(start: int, limit: int, widths: dict[int, int]) -> int:
        tag = take(1)[0]
        if start <= tag < limit:
            return tag - start
        return int.from_bytes(take(widths[tag]), "big")

    count = length(0x80, 0x90, {0xde: 2, 0xdf: 4})
    found = None
    for i in range(count):
        filename = take(length(0xa0, 0xc0, {0xd9: 1, 0xda: 2})).decode()
        if i == 0:
            if take(2) != b"\xd4r":
                return None
            record = take(1)
            fields = b"\x94\xa9checkedAt\xa6digest\xa4mode\xa4size"
            if take(len(fields)) != fields:
                return None
        elif take(1) != record:
            return None
        if take(1) != b"\xcb":
            return None
        take(8)  # checkedAt 时间戳
        if take(2) != b"\xd9\x80":
            return None
        digest = take(128).decode("ascii")
        unsigned = {0xcc: 1, 0xcd: 2, 0xce: 4, 0xcf: 8}
        length(0, 128, unsigned)  # mode
        recorded_size = length(0, 128, unsigned)
        if filename == relative:
            if found is not None or recorded_size != size:
                return None
            found = digest
    return None if stream.read(1) else found


class PackageFiles:
    def __init__(self, modules: Path):
        self.virtual = modules / ".pnpm"
        self.packages: dict[str, tuple[str, str, str]] | None = None

    def _load(self) -> None:
        # 安装时的锁文件描述磁盘上的实际版本，项目锁可能在切换分支后已经改变。
        self.packages = {}
        lock = self.virtual / "lock.yaml"
        if lock.is_symlink() or not lock.is_file():
            return
        for name, version, integrity in PACKAGE.findall(lock.read_text(encoding="utf-8")):
            key = f"{name.replace('/', '+')}@{version}"
            self.packages[key] = (name, version, integrity)

    def matches(self, entry: Path) -> bool:
        """索引记录和文件内容均匹配才放行。绝不打印配置内容或向网络发送数据。"""
        if entry.is_symlink() or not entry.is_relative_to(self.virtual):
            return False
        parts = entry.relative_to(self.virtual).parts
        if len(parts) < 4 or parts[1] != "node_modules":
            return False
        try:
            if self.packages is None:
                self._load()
            assert self.packages is not None
            # 对带 peer 后缀的目录也要求真实包路径和安装版本匹配。
            # 从 node_modules 后的真实包名定位版本起点，peer 后缀也可能含多个 @。
            folder = "/".join(parts[2:4]) if parts[2].startswith("@") else parts[2]
            prefix = folder.replace("/", "+") + "@"
            if not parts[0].startswith(prefix):
                return False
            key = prefix + parts[0][len(prefix):].partition("_")[0]
            if key not in self.packages:
                return False
            name, version, integrity = self.packages[key]
            if name != folder:
                return False
            package = self.virtual / parts[0] / "node_modules" / name
            relative = entry.relative_to(package).as_posix()
            digest = base64.b64decode(integrity, validate=True).hex()
            store = store_root()
            indexes = (
                store / "v3/files" / digest[:2] / f"{digest[2:]}-index.json",
                store / "v10/index" / digest[:2] / f"{digest[2:64]}-{key}.json",
            )
            for index in indexes:
                if not index.is_file() or index.is_symlink():
                    continue
                record = json.loads(index.read_bytes())
                if record["name"] != name or record["version"] != version:
                    continue
                metadata = record["files"][relative]
                if entry.stat().st_size != metadata["size"]:
                    return False
                # 不能直接对比 store 中的文件：硬链接原地写入时两份内容会一起变化。
                with entry.open("rb") as stream:
                    actual = hashlib.file_digest(stream, "sha512").digest()
                return metadata["integrity"] == "sha512-" + base64.b64encode(actual).decode("ascii")
            expected = _v11_digest(
                store, f"sha512-{integrity}\t{name}@{version}", relative, entry.stat().st_size
            )
            if expected:
                with entry.open("rb") as stream:
                    return hashlib.file_digest(stream, "sha512").hexdigest() == expected
        except (OSError, ValueError, KeyError, TypeError, RecursionError, sqlite3.Error):
            return False
        return False
