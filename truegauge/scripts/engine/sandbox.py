"""Isolated temporary sandbox workspace for safe candidate skill editing, baseline comparison & verified promotion."""
from __future__ import annotations

import filecmp
import json
from pathlib import Path
import shutil
import subprocess
from typing import Any

from .budget import check_budget
from .common import git_head_short, utc_now_iso, write_json

_SKIP_DIRS = {".git", ".truegauge", "__pycache__", ".pytest_cache", "node_modules", ".venv", "venv"}


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _copy_skill_tree(src: Path, dst: Path) -> tuple[int, list[str]]:
    """Copy skill files safely into dst, rejecting external/dangling symlinks so the sandbox stays 100% isolated."""
    src_root = src.resolve()
    dst.mkdir(parents=True, exist_ok=True)
    copied = 0
    skipped_symlinks: list[str] = []

    def _walk(cur_src: Path, cur_dst: Path) -> None:
        nonlocal copied
        cur_dst.mkdir(parents=True, exist_ok=True)
        for item in sorted(cur_src.iterdir()):
            if item.name in _SKIP_DIRS or item.name == ".DS_Store" or item.name.endswith(".pyc"):
                continue
            target = cur_dst / item.name
            if item.is_symlink():
                if not item.exists() or not _is_within(item, src_root):
                    skipped_symlinks.append(item.relative_to(src_root).as_posix())
                    continue
                resolved = item.resolve()
                if resolved.is_dir():
                    _walk(resolved, target)
                elif resolved.is_file():
                    shutil.copy2(resolved, target)
                    copied += 1
            elif item.is_dir():
                _walk(item, target)
            elif item.is_file():
                shutil.copy2(item, target)
                copied += 1

    _walk(src_root, dst)
    return copied, skipped_symlinks


def _export_git_ref_tree(repo: Path, git_ref: str, dst: Path) -> bool:
    """Export a clean snapshot of git_ref into dst without sharing .git state."""
    dst.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        ["git", "-C", str(repo), "archive", "--format=tar", git_ref],
        capture_output=True,
    )
    if proc.returncode != 0 or not proc.stdout:
        return False
    unpack = subprocess.run(["tar", "-xf", "-", "-C", str(dst)], input=proc.stdout, capture_output=True)
    if unpack.returncode != 0:
        return False
    for skip in _SKIP_DIRS:
        p = dst / skip
        if p.exists():
            shutil.rmtree(p, ignore_errors=True)
    return True


def _init_local_git(directory: Path) -> None:
    """Initialize a standalone local git repo inside candidate dir for clean diff/rollback without touching target repo."""
    try:
        subprocess.run(["git", "-C", str(directory), "init", "-q"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(directory), "config", "user.email", "truegauge@local"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(directory), "config", "user.name", "TrueGauge Sandbox"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(directory), "add", "-A"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(directory), "commit", "-q", "-m", "baseline"], check=True, capture_output=True)
    except Exception:
        pass


def create_sandbox(
    target_repo: Path,
    *,
    out_dir: Path,
    baseline_ref: str = "WORKING_TREE",
    force: bool = False,
) -> dict[str, Any]:
    """Create an isolated temporary sandbox with read-only arm_a_baseline and editable arm_b_candidate copies."""
    target = target_repo.expanduser().resolve()
    sb = out_dir.expanduser().resolve()
    if sb.exists() and any(sb.iterdir()):
        if not force:
            raise FileExistsError(f"Sandbox directory already exists and is non-empty: {sb} (pass --force to recreate)")
        shutil.rmtree(sb)
    sb.mkdir(parents=True, exist_ok=True)

    arm_a = sb / "arm_a_baseline"
    arm_b = sb / "arm_b_candidate"
    packets_dir = sb / "packets"
    packets_dir.mkdir(parents=True, exist_ok=True)

    used_git_ref = False
    baseline_warning = None
    skipped_symlinks: list[str] = []
    if baseline_ref and baseline_ref.upper() != "WORKING_TREE":
        used_git_ref = _export_git_ref_tree(target, baseline_ref, arm_a)
        if not used_git_ref:
            if baseline_ref.upper() == "HEAD":
                baseline_warning = (
                    f"Target '{target}' has no valid git HEAD; fell back cleanly to WORKING_TREE snapshot."
                )
                _, skipped_symlinks = _copy_skill_tree(target, arm_a)
            else:
                raise ValueError(f"Could not export git ref '{baseline_ref}' from {target}")
    else:
        _, skipped_symlinks = _copy_skill_tree(target, arm_a)

    _copy_skill_tree(arm_a, arm_b)
    _init_local_git(arm_b)

    meta = {
        "schema_version": "1.0",
        "created_at": utc_now_iso(),
        "target_repo": str(target),
        "target_git_head": git_head_short(target),
        "baseline_ref": baseline_ref if used_git_ref else "WORKING_TREE",
        "baseline_warning": baseline_warning,
        "skipped_external_symlinks": skipped_symlinks,
        "sandbox_dir": str(sb),
        "arm_a_dir": str(arm_a),
        "arm_b_dir": str(arm_b),
        "packets_dir": str(packets_dir),
    }
    write_json(sb / "sandbox_meta.json", meta)
    return meta


def _collect_rel_files(root: Path) -> set[str]:
    out: set[str] = set()
    for p in root.rglob("*"):
        if not p.is_file():
            continue
        rel_parts = p.relative_to(root).parts
        if any(part in _SKIP_DIRS for part in rel_parts) or p.name == ".DS_Store":
            continue
        out.add(p.relative_to(root).as_posix())
    return out


def diff_sandbox(sandbox_dir: Path, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """Compare arm_a_baseline vs arm_b_candidate in the sandbox and compute rule budget delta."""
    sb = sandbox_dir.expanduser().resolve()
    meta = json.loads((sb / "sandbox_meta.json").read_text(encoding="utf-8"))
    arm_a = Path(meta["arm_a_dir"])
    arm_b = Path(meta["arm_b_dir"])

    files_a = _collect_rel_files(arm_a)
    files_b = _collect_rel_files(arm_b)
    added = sorted(files_b - files_a)
    deleted = sorted(files_a - files_b)
    modified: list[str] = []
    for rel in sorted(files_a & files_b):
        if not filecmp.cmp(arm_a / rel, arm_b / rel, shallow=False):
            modified.append(rel)

    budget_delta = None
    if cfg is not None:
        try:
            ba = check_budget(arm_a, cfg)
            bb = check_budget(arm_b, cfg)
            budget_delta = {
                "baseline_total_chars": ba["total_chars"],
                "candidate_total_chars": bb["total_chars"],
                "delta_chars": bb["total_chars"] - ba["total_chars"],
                "candidate_budget_passed": bb["passed"],
                "candidate_violations": bb["violations"],
            }
        except Exception:
            budget_delta = None

    return {
        "sandbox_dir": str(sb),
        "target_repo": meta["target_repo"],
        "has_changes": bool(added or deleted or modified),
        "added": added,
        "modified": modified,
        "deleted": deleted,
        "budget_delta": budget_delta,
    }


def promote_sandbox(
    sandbox_dir: Path,
    *,
    dry_run: bool = False,
    force: bool = False,
) -> dict[str, Any]:
    """Apply verified candidate edits from arm_b_candidate back into the real target skill repository."""
    sb = sandbox_dir.expanduser().resolve()
    meta = json.loads((sb / "sandbox_meta.json").read_text(encoding="utf-8"))
    target = Path(meta["target_repo"]).expanduser().resolve()
    arm_a = Path(meta["arm_a_dir"])
    arm_b = Path(meta["arm_b_dir"])

    d = diff_sandbox(sb)
    conflicts: list[str] = []
    for rel in d["modified"] + d["deleted"]:
        t_file = target / rel
        a_file = arm_a / rel
        if t_file.exists() != a_file.exists():
            conflicts.append(rel)
        elif t_file.is_file() and a_file.is_file() and not filecmp.cmp(t_file, a_file, shallow=False):
            conflicts.append(rel)
    for rel in d["added"]:
        if (target / rel).exists():
            conflicts.append(rel)

    if conflicts and not force:
        raise ValueError(
            f"Target repository diverged since sandbox creation on: {', '.join(conflicts)} "
            "(review changes or pass --force to overwrite)"
        )

    if not dry_run:
        for rel in d["added"] + d["modified"]:
            src = arm_b / rel
            dst = target / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            if dst.is_symlink():
                dst.unlink()
            shutil.copy2(src, dst)
        for rel in d["deleted"]:
            dst = target / rel
            if dst.is_symlink() or dst.is_file():
                dst.unlink()

    return {
        "status": "DRY_RUN" if dry_run else "PROMOTED",
        "target_repo": str(target),
        "added": d["added"],
        "modified": d["modified"],
        "deleted": d["deleted"],
        "conflicts_overwritten": conflicts if force else [],
    }


def clean_sandbox(sandbox_dir: Path) -> dict[str, Any]:
    """Remove a temporary TrueGauge sandbox directory after verifying sandbox_meta.json."""
    sb = sandbox_dir.expanduser().resolve()
    meta_file = sb / "sandbox_meta.json"
    if not meta_file.is_file():
        raise ValueError(f"Refusing to remove directory without sandbox_meta.json: {sb}")
    shutil.rmtree(sb)
    return {"status": "CLEANED", "removed": str(sb)}
