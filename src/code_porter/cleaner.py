"""Discover and remove regenerable junk directories from local projects."""

from __future__ import annotations

import shutil
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, fields
from pathlib import Path

from .clean_guard import audit, protected_dir, protected_parent
from .clean_process import activity
from .clean_usage import Link, Usage, estimate
from .junk import contextual_junk_profile
from .scanner import ScanOptions, discover_projects

# Never delete these, even if a profile somehow listed them.
PROTECTED_DIR_NAMES = {".git"}

# Unambiguous junk dir names grouped by rebuild risk.
# dry-run previews all profiles; apply only deletes selected ones.
# Matching is basename-only: nested caches (e.g. .tmp/uv-cache) are cleaned
# without deleting a mixed parent like .tmp that may hold real project files.
CLEAN_PROFILES: dict[str, frozenset[str]] = {
    "deps": frozenset(
        {
            "node_modules",
            ".venv",
            "venv",
            ".uv-cache",
            "uv-cache",  # project-local UV_CACHE_DIR (often under .tmp/)
            ".pnpm-store",
            "gomodcache",  # project-local GOMODCACHE
            ".gomodcache",
        }
    ),
    "cache": frozenset(
        {
            ".cache",
            ".next",
            ".turbo",
            ".parcel-cache",
            ".nuxt",
            ".output",
            "__pycache__",
            ".pytest_cache",
            ".mypy_cache",
            ".ruff_cache",
            ".tox",
            ".nox",
            ".eggs",
            "htmlcov",
            ".ipynb_checkpoints",
            "gocache",  # project-local GOCACHE
            ".gocache",
            ".vs",
        }
    ),
    "build": frozenset(
        {
            "dist",
            "build",
            "target",
            "out",
            "coverage",
        }
    ),
}

PROFILE_ORDER = ("deps", "cache", "build")
PROFILE_CHOICES = (*PROFILE_ORDER, "all")

# Extra UI labels for contextual names that are not in CLEAN_PROFILES.
_PROFILE_CONTEXTUAL_LABELS: dict[str, tuple[str, ...]] = {
    "deps": ("packages (NuGet)",),
    "build": ("bin (.NET)", "obj (.NET)", "TestResults (.NET)"),
}


@dataclass(slots=True)
class CleanTarget:
    """One junk directory discovered under a project root."""

    project_name: str
    project_path: str
    path: str
    name: str
    profile: str
    size_bytes: int
    status: str = "pending"  # pending | deleted | failed | skipped
    detail: str = ""
    usage: Usage = field(default_factory=Usage, repr=False, compare=False)
    snapshot: bytes = field(default=b"", repr=False, compare=False)

    def to_dict(self) -> dict[str, object]:
        """Serialize this target for JSON output."""
        # 避免 asdict 深拷贝大量共享文件记录，报告只包含统计值。
        data = {f.name: getattr(self, f.name) for f in fields(self) if f.name not in {"snapshot", "usage"}}
        if self.status in {"pending", "deleted"}:
            data["standalone_reclaimable_bytes"] = estimate([self.usage])["reclaimable_bytes"]
        data["size_human"] = format_size(self.size_bytes)
        return data

    @property
    def size_human(self) -> str:
        """Human-readable size for terminal tables."""
        return format_size(self.size_bytes)


@dataclass(slots=True)
class CleanPlan:
    """Full clean discovery result across one or more roots."""

    projects: list[str] = field(default_factory=list)
    targets: list[CleanTarget] = field(default_factory=list)
    process_check: str = "unavailable"

    def filter_profiles(self, profiles: Iterable[str]) -> "CleanPlan":
        """Return a new plan containing only targets in the given profiles."""
        wanted = normalize_profiles(profiles)
        return CleanPlan(
            projects=list(self.projects),
            process_check=self.process_check,
            targets=[item for item in self.targets if item.profile in wanted],
        )

    def to_dict(self) -> dict[str, object]:
        """Serialize plan for JSON output."""
        return {
            "projects": list(self.projects),
            "process_check": self.process_check,
            "targets": [item.to_dict() for item in self.targets],
            "summary": summarize_targets(self.targets),
        }


def format_size(size_bytes: int) -> str:
    """Format a byte count as a short human-readable string."""
    size = float(size_bytes)
    units = ["B", "KB", "MB", "GB", "TB"]
    for unit in units:
        if size < 1024 or unit == units[-1]:
            if unit == "B":
                return f"{int(size)}{unit}"
            return f"{size:.1f}{unit}"
        size /= 1024
    return f"{size:.1f}TB"


def normalize_profiles(profiles: Iterable[str]) -> set[str]:
    """Normalize profile names; expand ``all`` into deps/cache/build."""
    result: set[str] = set()
    for raw in profiles:
        name = raw.strip().lower()
        if not name:
            continue
        if name == "all":
            result.update(PROFILE_ORDER)
            continue
        if name not in CLEAN_PROFILES:
            raise ValueError(f"Unknown clean profile: {raw}")
        result.add(name)
    return result


def list_parent_filenames(directory: Path) -> list[str]:
    """List file names in a directory; return empty on permission or IO errors."""
    try:
        return [entry.name for entry in directory.iterdir() if entry.is_file()]
    except OSError:
        return []


def profile_for_dirname(name: str) -> str | None:
    """Map an unambiguous directory basename to its clean profile, if any.

    Does not apply contextual rules: ``bin`` / ``obj`` / ``TestResults`` /
    NuGet ``packages`` always return None here.
    """
    if name in PROTECTED_DIR_NAMES:
        return None
    for profile in PROFILE_ORDER:
        if name in CLEAN_PROFILES[profile]:
            return profile
    return None


def profile_for_directory(
    name: str,
    parent_files: Iterable[str] | None = None,
    directory: Path | None = None,
) -> str | None:
    """Resolve a directory's clean profile using basename, then contextual rules.

    Unambiguous names (node_modules, dist, .vs, ...) match by basename only.
    Ambiguous names (bin, obj, TestResults, NuGet packages) use neighbor files
    and, when needed, a peek inside ``directory``.
    """
    if name in PROTECTED_DIR_NAMES:
        return None
    profile = profile_for_dirname(name)
    if profile is not None:
        return profile
    if parent_files is None:
        return None
    return contextual_junk_profile(name, parent_files, directory)


def profile_for_path(path: Path) -> str | None:
    """Resolve a live directory path to a clean profile, or None if it is not junk.

    Used at apply time so deletion uses the same neighbor-file rule as discovery.
    """
    return profile_for_directory(
        path.name,
        parent_files=list_parent_filenames(path.parent),
        directory=path,
    )


def profile_label_names(profile: str) -> list[str]:
    """Directory names shown in UI for a profile, including contextual .NET dirs."""
    names = sorted(CLEAN_PROFILES[profile])
    names.extend(_PROFILE_CONTEXTUAL_LABELS.get(profile, ()))
    return names


def list_project_roots(roots: list[Path], options: ScanOptions) -> list[tuple[Path, str]]:
    """Discover project roots without running full export inspection."""
    project_roots: dict[Path, str] = {}
    for root in roots:
        for candidate, project_type in discover_projects(root, options.excludes, options.depth).items():
            current = project_roots.get(candidate)
            if current is None or current == "unknown":
                project_roots[candidate] = project_type.value
    return sorted(project_roots.items(), key=lambda item: str(item[0]).lower())


def discover_clean_targets(
    roots: list[Path],
    options: ScanOptions,
    *,
    on_project_scanned: Callable[[Path, int, int], None] | None = None,
) -> CleanPlan:
    """Walk project trees and collect regenerable junk directories for all profiles."""
    projects = list_project_roots(roots, options)
    all_roots = {path for path, _ in projects}
    targets: list[CleanTarget] = []
    total = len(projects)
    pool: dict[Link, Link] = {}

    for index, (project_path, _project_type) in enumerate(projects, start=1):
        targets.extend(_discover_targets_in_project(project_path, all_roots, pool))
        if on_project_scanned is not None:
            on_project_scanned(project_path, index, total)

    # 在耗时的文件遍历完成后取一次进程快照，预览和 JSON 使用相同的保护结果。
    busy = activity(roots)
    for target in targets:
        if target.status == "pending" and (reason := busy.reason(Path(target.path), Path(target.project_path))):
            target.status, target.detail = "skipped", reason

    # PROFILE_ORDER first (deps → cache → build), then largest reclaimable, then path.
    profile_rank = {name: index for index, name in enumerate(PROFILE_ORDER)}
    targets.sort(
        key=lambda item: (
            profile_rank.get(item.profile, 99),
            -item.size_bytes,
            item.path.lower(),
        )
    )
    return CleanPlan(
        projects=[path.name for path, _ in projects],
        process_check="visible-linux-proc" if busy.available else "unavailable",
        targets=targets,
    )


def _discover_targets_in_project(
    project_path: Path, all_project_roots: set[Path], pool: dict[Link, Link],
) -> list[CleanTarget]:
    """Find clean targets under one project, skipping nested project roots and .git."""
    found: list[CleanTarget] = []
    # 扫描器也可能将缓存内的工程识别为独立项目，入口处再次限制范围。
    if protected_parent(project_path):
        return found
    try:
        walker = project_path.walk(top_down=True)
    except OSError:
        return found

    for current_path, dir_names, file_names in walker:
        # Nested projects are cleaned via their own root, not the parent walk.
        if current_path != project_path and current_path in all_project_roots:
            dir_names.clear()
            continue

        # Never enter .git.
        dir_names[:] = [name for name in dir_names if name not in PROTECTED_DIR_NAMES]

        matched_names: list[str] = []
        parent_files = file_names
        for name in list(dir_names):
            profile = profile_for_directory(
                name,
                parent_files=parent_files,
                directory=current_path / name,
            )
            if profile is None:
                if protected_dir(current_path / name):
                    matched_names.append(name)
                continue
            matched_names.append(name)
            target_path = current_path / name
            usage = Usage()
            size_bytes, reason, snapshot = audit(target_path, usage=usage, pool=pool)
            found.append(
                CleanTarget(
                    project_name=project_path.name,
                    project_path=str(project_path),
                    path=str(target_path),
                    name=name,
                    profile=profile,
                    size_bytes=size_bytes,
                    status="skipped" if reason else "pending",
                    detail=reason,
                    snapshot=snapshot,
                    usage=usage,
                )
            )

        # Do not descend into directories we plan to delete.
        if matched_names:
            remove = set(matched_names)
            dir_names[:] = [name for name in dir_names if name not in remove]

    return found


def summarize_targets(targets: list[CleanTarget]) -> dict[str, object]:
    """Build aggregate counts and sizes for a target list."""
    by_profile: dict[str, dict[str, int]] = {
        profile: {"count": 0, "bytes": 0} for profile in PROFILE_ORDER
    }
    status_counts: dict[str, int] = {}
    total_bytes = 0
    for item in targets:
        bucket = by_profile.setdefault(item.profile, {"count": 0, "bytes": 0})
        bucket["count"] += 1
        bucket["bytes"] += item.size_bytes
        total_bytes += item.size_bytes
        status_counts[item.status] = status_counts.get(item.status, 0) + 1
    return {
        "target_count": len(targets),
        "pending_usage": estimate(t.usage for t in targets if t.status == "pending"),
        "deleted_usage": estimate(t.usage for t in targets if t.status == "deleted"),
        "pending_bytes": sum(t.size_bytes for t in targets if t.status == "pending"),
        "pending_count": status_counts.get("pending", 0),
        "total_bytes": total_bytes,
        "total_human": format_size(total_bytes),
        "by_profile": {
            profile: {
                "count": data["count"],
                "bytes": data["bytes"],
                "size_human": format_size(data["bytes"]),
            }
            for profile, data in by_profile.items()
            if data["count"] > 0 or profile in PROFILE_ORDER
        },
        "by_status": status_counts,
    }


def apply_clean_targets(
    targets: list[CleanTarget],
    *,
    on_target_processed: Callable[[CleanTarget, int, int], None] | None = None,
) -> list[CleanTarget]:
    """Delete target directories in place and update each target's status."""
    total = len(targets)
    unlinked: Counter[tuple[int, int]] = Counter()
    for index, target in enumerate(targets, start=1):
        path = Path(target.path)
        if target.status != "pending":
            pass
        elif not path.exists():
            target.status = "skipped"
            target.detail = "path does not exist"
        elif not path.is_dir():
            target.status = "skipped"
            target.detail = "not a directory"
        elif path.name in PROTECTED_DIR_NAMES:
            target.status = "skipped"
            target.detail = "protected directory"
        elif profile_for_path(path) is None:
            target.status = "skipped"
            target.detail = "directory is not in any clean profile"
        else:
            try:
                _, reason, snapshot = audit(path, unlinked=unlinked)
                project = Path(target.project_path)
                if not reason and snapshot == target.snapshot:
                    reason = activity([project]).reason(path, project)
                if reason or not target.snapshot or snapshot != target.snapshot:
                    target.status = "skipped"
                    target.detail = reason or "预览缺失或目录已变化"
                else:
                    shutil.rmtree(path)
                    unlinked.update((link.device, link.inode) for link in target.usage.shared)
                    target.status = "deleted"
                    target.detail = f"removed {target.size_human} logical"
            except OSError as error:
                target.status = "failed"
                target.detail = str(error) or error.__class__.__name__

        if on_target_processed is not None:
            on_target_processed(target, index, total)
    return targets
