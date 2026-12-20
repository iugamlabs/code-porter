"""按一次选择的范围估算文件数据占用，不为共享硬链接指定一个任意的“所有者”。"""
from __future__ import annotations

import os
import stat
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import NamedTuple


class Link(NamedTuple):
    device: int
    inode: int
    links: int
    allocated: int


@dataclass(slots=True)
class Usage:
    # 普通文件直接累计；仅多链接文件需要保留身份以便用户改变勾选后重算。
    single: int = 0
    shared: list[Link] = field(default_factory=list)
    logical_fallback: bool = False

    def add(self, info: os.stat_result, pool: dict[Link, Link]) -> None:
        if hasattr(info, "st_blocks"):
            allocated = info.st_blocks * 512
        else:
            self.logical_fallback = True
            allocated = 0 if stat.S_ISDIR(info.st_mode) else info.st_size
        # 目录的 nlink 包含子目录的 ".."，不能按普通文件的外部链接处理。
        if stat.S_ISDIR(info.st_mode) or info.st_nlink == 1:
            self.single += allocated
        else:
            link = Link(info.st_dev, info.st_ino, info.st_nlink, allocated)
            # 在多个依赖树之间复用不可变记录，避免按路径复制元数据。
            self.shared.append(pool.setdefault(link, link))


def estimate(items: Iterable[Usage]) -> dict[str, int | bool]:
    single = 0
    fallback = False
    counts: Counter[Link] = Counter()
    for usage in items:
        single += usage.single
        fallback |= usage.logical_fallback
        counts.update(usage.shared)
    # 没选到最后一个链接时，删除目录不会回收这部分数据块。
    unique = single + sum(link.allocated for link in counts)
    reclaimable = single + sum(link.allocated for link, n in counts.items() if n == link.links)
    return {
        "unique_bytes": unique,
        "reclaimable_bytes": reclaimable,
        "retained_bytes": unique - reclaimable,
        "logical_fallback": fallback,
    }
