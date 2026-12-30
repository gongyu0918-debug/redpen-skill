"""Isolated temporary sandbox workspace for safe candidate skill editing, baseline comparison & verified promotion."""
from __future__ import annotations

import filecmp
import fnmatch
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from typing import Any

from budget import check_budget
from common import git_head_short, sha256_text, utc_now_iso, write_json

_SKIP_DIRS = {
    ".git",
    ".redpen",
    ".flywheel",
    ".redpen_state",
    "__pycache__",
    ".pytest_cache",
    "node_modules",
    ".venv",
    "venv",
}
_DEFAULT_EXAM_REL_EXCLUDES = ("eval/review", "eval/runs", "calibration", "holdouts", "packets")
_EXAM_DIR_SEGMENTS = {"calibration", "holdouts", "packets"}
_EXAM_MARKER_FILES = {
    "ground_truth.json",
    "verdicts.jsonl",
    "open_verdicts.jsonl",
    "certified_reviewers.json",
    "answer_key.json",
    "ab_answer_key.json",
    "gvg_answer_key.json",
    "calibration_key.json",
    "audit_meta.json",
    "extract_meta.json",
    "packet_ref.json",
    "packet_index.json",
}
_EXAM_FILE_GLOBS = (
    "ground_truth*.json",
    "cal_val*.json",
    "cal_dev*.json",
    "eval_batch*.json",
    "holdout*.json",
    "*answer_key*.json",
    "drafts.json",
    "telemetry.json",
)


def _is_exam_filename(name: str) -> bool:
    if name in _EXAM_MARKER_FILES:
        return True
    low = name.lower()
    return any(fnmatch.fnmatch(low, pat) for pat in _EXAM_FILE_GLOBS)


def _is_excluded_rel(rel_posix: str, extra_excludes: tuple[str, ...]) -> bool:
    norm = rel_posix.strip("/")
    parts = norm.split("/") if norm else []
    if any(p in _SKIP_DIRS or p in _EXAM_DIR_SEGMENTS for p in parts):
        return True
    for ex in extra_excludes:
        ex_norm = ex.strip("/")
        if not ex_norm:
            continue
        if norm == ex_norm or norm.startswith(ex_norm + "/") or f"/{ex_norm}/" in f"/{norm}/" or norm.endswith("/" + ex_norm):
            return True
    return False


def _dir_contains_exam_markers(path: Path) -> bool:
    try:
        return any((path / m).is_file() for m in _EXAM_MARKER_FILES)
    except Exception:
        return False


def _path_under_exam_marker_dir(resolved_target: Path, src_root: Path) -> bool:
    """Return True if resolved_target (or any ancestor inside src_root) sits inside a marker-excluded exam dir."""
    cur = resolved_target if resolved_target.is_dir() else resolved_target.parent
    root_res = src_root.resolve()
    while True:
        if cur == root_res:
            return False
        if _dir_contains_exam_markers(cur):
            return True
        if cur.parent == cur or not _is_within(cur.parent, root_res):
            return False
        cur = cur.parent


def _assert_no_symlink_escape(dst: Path, root: Path, *, allow_leaf_symlink: bool = False) -> None:
    """Verify every ancestor component between root and dst is contained inside root with no escaping symlink."""
    root_res = root.resolve()
    rel = dst.relative_to(root)
    cur = root
    parts = rel.parts
    for idx, part in enumerate(parts):
        cur = cur / part
        is_leaf = idx == len(parts) - 1
        if cur.is_symlink() and not (allow_leaf_symlink and is_leaf):
            raise ValueError(f"Refusing to write through symlink inside target repository: {cur}")
        if cur.exists() and not _is_within(cur, root_res):
            raise ValueError(f"Path escapes target repository boundary: {cur}")
    if not _is_within(dst.parent, root_res):
        raise ValueError(f"Destination escapes target repository boundary: {dst}")


def max_tree_mtime_ns(root: Path) -> int:
    """Return maximum st_mtime_ns across all non-skipped files and internal symlinks under root."""
    mx = 0
    files, symlinks = _collect_rel_entries(root)
    for rel in files | set(symlinks):
        fp = root / rel
        try:
            mx = max(mx, fp.lstat().st_mtime_ns)
            if fp.is_symlink() and fp.exists():
                mx = max(mx, fp.stat().st_mtime_ns)
        except OSError:
            pass
    return mx


def _collect_rel_entries(
    root: Path,
    *,
    exclude_paths: tuple[str, ...] | None = None,
) -> tuple[set[str], dict[str, str]]:
    """Collect regular files and validated internal symlinks (file or dir) without descending into symlinked dirs."""
    r_root = root.resolve()
    files: set[str] = set()
    symlinks: dict[str, str] = {}

    def _walk(cur: Path, rel_prefix: str = "") -> None:
        for item in sorted(cur.iterdir()):
            if item.name in _SKIP_DIRS or item.name == ".DS_Store" or item.name.endswith(".pyc"):
                continue
            rel_posix = f"{rel_prefix}/{item.name}" if rel_prefix else item.name
            if exclude_paths is not None and _is_excluded_rel(rel_posix, exclude_paths):
                continue
            if item.is_symlink():
                if not item.exists() or not _is_within(item, r_root):
                    continue
                resolved = item.resolve()
                res_rel = resolved.relative_to(r_root).as_posix()
                if exclude_paths is not None and (
                    _is_excluded_rel(res_rel, exclude_paths)
                    or _is_exam_filename(resolved.name)
                    or _path_under_exam_marker_dir(resolved, r_root)
                    or (resolved.is_dir() and _dir_contains_exam_markers(resolved))
                ):
                    continue
                symlinks[rel_posix] = res_rel
                continue
            if item.is_dir():
                if exclude_paths is not None and _dir_contains_exam_markers(item):
                    continue
                _walk(item, rel_posix)
            elif item.is_file():
                if exclude_paths is not None and _is_exam_filename(item.name):
                    continue
                files.add(rel_posix)

    _walk(r_root)
    return files, symlinks


def _collect_filtered_target_files(
    target: Path,
    *,
    exclude_paths: tuple[str, ...] = _DEFAULT_EXAM_REL_EXCLUDES,
) -> set[str]:
    """Collect relative file paths in target_repo using the exact same exclusions as _copy_skill_tree."""
    files, _ = _collect_rel_entries(target, exclude_paths=exclude_paths)
    return files


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _copy_skill_tree(
    src: Path,
    dst: Path,
    *,
    exclude_paths: tuple[str, ...] = _DEFAULT_EXAM_REL_EXCLUDES,
) -> tuple[int, list[str], list[str]]:
    """Copy skill files safely into dst, excluding state/exam directories and external/dangling symlinks."""
    src_root = src.resolve()
    dst.mkdir(parents=True, exist_ok=True)
    copied = 0
    skipped_symlinks: list[str] = []
    excluded_exam_dirs: list[str] = []

    def _walk(cur_src: Path, cur_dst: Path) -> None:
        nonlocal copied
        cur_dst.mkdir(parents=True, exist_ok=True)
        for item in sorted(cur_src.iterdir()):
            if item.name in _SKIP_DIRS or item.name == ".DS_Store" or item.name.endswith(".pyc"):
                continue
            rel_posix = item.relative_to(src_root).as_posix()
            if _is_excluded_rel(rel_posix, exclude_paths):
                excluded_exam_dirs.append(rel_posix)
                continue
            target = cur_dst / item.name
            if item.is_symlink():
                if not item.exists() or not _is_within(item, src_root):
                    skipped_symlinks.append(rel_posix)
                    continue
                resolved = item.resolve()
                res_rel = resolved.relative_to(src_root).as_posix()
                if (
                    _is_excluded_rel(res_rel, exclude_paths)
                    or _is_exam_filename(resolved.name)
                    or _path_under_exam_marker_dir(resolved, src_root)
                ):
                    excluded_exam_dirs.append(rel_posix)
                    continue
                if resolved.is_dir() and _dir_contains_exam_markers(resolved):
                    excluded_exam_dirs.append(rel_posix)
                    continue
                # Preserve validated internal symlinks (both file and directory) as safe relative symlinks so alias semantics stay identical!
                rel_link_target = os.path.relpath(resolved, cur_src)
                os.symlink(rel_link_target, target)
                copied += 1
            elif item.is_dir():
                if _dir_contains_exam_markers(item):
                    excluded_exam_dirs.append(rel_posix)
                    continue
                _walk(item, target)
            elif item.is_file():
                if _is_exam_filename(item.name):
                    excluded_exam_dirs.append(rel_posix)
                    continue
                shutil.copy2(item, target)
                copied += 1

    _walk(src_root, dst)
    return copied, skipped_symlinks, sorted(set(excluded_exam_dirs))


def _export_git_ref_tree(
    repo: Path,
    git_ref: str,
    dst: Path,
    *,
    exclude_paths: tuple[str, ...] = _DEFAULT_EXAM_REL_EXCLUDES,
) -> tuple[bool, list[str]]:
    """Export a clean snapshot of git_ref into dst via temporary unpack + _copy_skill_tree (100% identical exam isolation)."""
    proc = subprocess.run(
        ["git", "-C", str(repo), "archive", "--format=tar", git_ref],
        capture_output=True,
    )
    if proc.returncode != 0 or not proc.stdout:
        return False, []
    with tempfile.TemporaryDirectory(prefix="redpen_git_unpack_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        unpack = subprocess.run(["tar", "-xf", "-", "-C", str(tmp_root)], input=proc.stdout, capture_output=True)
        if unpack.returncode != 0:
            return False, []
        _, skipped_links, excluded = _copy_skill_tree(tmp_root, dst, exclude_paths=exclude_paths)
        return True, sorted(set(excluded + skipped_links))


def _find_external_symlinks(root: Path) -> list[str]:
    """Detect any unsafe symlink under root (external, dangling, or resolving into skipped/exam/marker dirs such as .git/)."""
    root_res = root.resolve()
    bad: list[str] = []
    for p in root.rglob("*"):
        if not p.is_symlink():
            continue
        rel_parts = p.relative_to(root).parts
        if any(part in _SKIP_DIRS for part in rel_parts):
            continue
        if not p.exists() or not _is_within(p, root_res):
            bad.append(p.relative_to(root).as_posix())
            continue
        resolved = p.resolve()
        target_rel = resolved.relative_to(root_res).as_posix()
        if (
            _is_excluded_rel(target_rel, _DEFAULT_EXAM_REL_EXCLUDES)
            or _is_exam_filename(resolved.name)
            or _path_under_exam_marker_dir(resolved, root_res)
        ):
            bad.append(p.relative_to(root).as_posix())
    return sorted(bad)


def compute_tree_hash(root: Path) -> str:
    """Compute a deterministic SHA-256 hash over all non-skipped regular files AND internal symlinks (file or dir)."""
    files, symlinks = _collect_rel_entries(root)
    parts: list[str] = []
    for rel in sorted(files):
        fp = root / rel
        digest = sha256_text(fp.read_bytes().decode("latin1"))
        parts.append(f"F:{rel}:{digest}")
    for rel in sorted(symlinks):
        fp = root / rel
        parts.append(f"L:{rel}:{fp.readlink()}->{symlinks[rel]}")
    return sha256_text("\n".join(parts))


def verify_sandbox_binding(
    sandbox_dir: Path,
    *,
    kind: str,
    expected_target: Path | None = None,
    bound_tree_sha256: str = "",
    bound_sandbox_dir: str = "",
    packet_id: str = "",
    packet_created_at_ns: int = 0,
    require_export_binding: bool = True,
) -> tuple[Path, Path, dict[str, Any], str]:
    """Validate sandbox target, symlink hygiene, snapshot hash, replay freshness & mtime BEFORE any import writes state."""
    sb = sandbox_dir.expanduser().resolve()
    meta_path = sb / "sandbox_meta.json"
    if not meta_path.is_file():
        raise FileNotFoundError(f"Sandbox metadata not found: {meta_path}")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    sb_target = Path(meta["target_repo"]).expanduser().resolve()
    if expected_target is not None and expected_target.expanduser().resolve() != sb_target:
        raise ValueError(
            f"Sandbox target mismatch on {kind} import: target is '{expected_target.expanduser().resolve()}', "
            f"but sandbox belongs to '{sb_target}'."
        )
    if bound_sandbox_dir:
        bound_sb = Path(bound_sandbox_dir).expanduser().resolve()
        if bound_sb != sb:
            raise ValueError(
                f"Sandbox directory mismatch on {kind} import: packet was exported for '{bound_sb}', "
                f"cannot certify different sandbox '{sb}'."
            )
    arm_a = Path(meta["arm_a_dir"])
    if meta.get("arm_a_tree_sha256") and compute_tree_hash(arm_a) != meta["arm_a_tree_sha256"]:
        raise ValueError("Sandbox arm_a_baseline was tampered with after sandbox creation.")
    arm_b = Path(meta["arm_b_dir"])
    ext_links = _find_external_symlinks(arm_b)
    if ext_links:
        raise ValueError(f"Refusing to certify sandbox with unsafe symlinks in arm_b_candidate: {ext_links}")
    if require_export_binding and not bound_tree_sha256:
        raise ValueError(
            f"Refusing to certify sandbox on {kind} import: packet was not bound to --sandbox at draft-import or export time. "
            "Pass --sandbox during draft-import and/or export so arm_b_candidate's exact snapshot hash is locked before judging."
        )
    cur_hash = compute_tree_hash(arm_b)
    if bound_tree_sha256 and bound_tree_sha256 != cur_hash:
        raise ValueError(
            f"Sandbox arm_b_candidate was modified AFTER evaluation export/drafting "
            f"(exported hash {bound_tree_sha256[:12]} != current {cur_hash[:12]}). Re-evaluate before recording."
        )
    if packet_created_at_ns > 0:
        cur_mtime = max_tree_mtime_ns(arm_b)
        if cur_mtime > packet_created_at_ns:
            raise ValueError(
                "Sandbox arm_b_candidate has files modified AFTER the evaluation packet was exported. "
                "Re-draft and re-evaluate the updated candidate before stamping."
            )
        # Refuse replaying a superseded older packet once a newer packet of the same gate exists on this snapshot!
        same_kind_evals = [
            ev
            for ev in (meta.get("evaluations") or [])
            if ev.get("kind") == kind and ev.get("arm_b_tree_sha256") == cur_hash
        ]
        for idx_ev, ev in enumerate(same_kind_evals):
            ev_ns = int(ev.get("packet_created_at_ns") or 0)
            ev_pid = str(ev.get("packet_id") or "")
            if ev_ns > packet_created_at_ns:
                raise ValueError(
                    f"Refusing to replay superseded {kind} packet '{packet_id or '<old>'}' "
                    f"over newer evaluation packet '{ev_pid or '<newer>'}'. Export a fresh packet to re-evaluate."
                )
            if packet_id and ev_pid and ev_pid != packet_id and ev_ns == packet_created_at_ns and ev.get("passed") is not True:
                raise ValueError(
                    f"Refusing to replay {kind} packet '{packet_id}' over failed packet '{ev_pid}'. "
                    "Export a fresh packet to re-evaluate."
                )
            if packet_id and ev_pid == packet_id:
                if ev.get("passed") is not True:
                    raise ValueError(
                        f"Refusing to re-import failed {kind} packet '{packet_id}'. Export a fresh packet to re-evaluate."
                    )
                if any(str(later.get("packet_id") or "") != packet_id for later in same_kind_evals[idx_ev + 1 :]):
                    raise ValueError(
                        f"Refusing to replay superseded {kind} packet '{packet_id}' after a newer evaluation was recorded. "
                        "Export a fresh packet to re-evaluate."
                    )
    return sb, meta_path, meta, cur_hash


def record_sandbox_evaluation(
    sandbox_dir: Path,
    *,
    kind: str,
    run_id: str,
    passed: bool,
    expected_target: Path | None = None,
    bound_tree_sha256: str = "",
    bound_sandbox_dir: str = "",
    packet_id: str = "",
    packet_created_at_ns: int = 0,
    require_export_binding: bool = True,
    case_ids: list[str] | None = None,
    source_hashes: list[str] | None = None,
    evaluated_case_ids: list[str] | None = None,
    evaluated_source_hashes: list[str] | None = None,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Bind an evaluation outcome to arm_b_candidate's exact snapshot, separating exported vs evaluated populations."""
    _, meta_path, meta, cur_hash = verify_sandbox_binding(
        sandbox_dir,
        kind=kind,
        expected_target=expected_target,
        bound_tree_sha256=bound_tree_sha256,
        bound_sandbox_dir=bound_sandbox_dir,
        packet_id=packet_id,
        packet_created_at_ns=packet_created_at_ns,
        require_export_binding=require_export_binding,
    )
    norm_cids = sorted({str(c).strip() for c in (case_ids or []) if str(c).strip()})
    norm_hashes = sorted({str(h).strip() for h in (source_hashes or []) if str(h).strip()})
    norm_eval_cids = (
        sorted({str(c).strip() for c in evaluated_case_ids if str(c).strip()})
        if evaluated_case_ids is not None
        else list(norm_cids)
    )
    norm_eval_hashes = (
        sorted({str(h).strip() for h in evaluated_source_hashes if str(h).strip()})
        if evaluated_source_hashes is not None
        else list(norm_hashes)
    )
    if passed:
        for ev in meta.get("evaluations") or []:
            if ev.get("kind") == kind and ev.get("arm_b_tree_sha256") == cur_hash and ev.get("passed") is not True:
                if packet_id and str(ev.get("packet_id") or "") == packet_id:
                    raise ValueError(
                        f"Refusing to overwrite recorded failure on {kind} packet '{packet_id}' with a replay pass. "
                        "Export a fresh packet to re-evaluate."
                    )
                prev_cids = set(str(c).strip() for c in (ev.get("case_ids") or []) if str(c).strip()) | set(
                    str(c).strip() for c in (ev.get("evaluated_case_ids") or []) if str(c).strip()
                )
                prev_hashes = set(str(h).strip() for h in (ev.get("source_hashes") or []) if str(h).strip()) | set(
                    str(h).strip() for h in (ev.get("evaluated_source_hashes") or []) if str(h).strip()
                )
                if prev_cids and not prev_cids.issubset(set(norm_eval_cids)):
                    missing_c = sorted(prev_cids - set(norm_eval_cids))
                    raise ValueError(
                        f"Refusing to supersede failed {kind} evaluation '{ev.get('run_id')}' without actually evaluating "
                        f"every previously failed case (missing evaluated case(s): {missing_c[:10]})."
                    )
                if prev_hashes and not prev_hashes.issubset(set(norm_eval_hashes)):
                    raise ValueError(
                        f"Refusing to supersede failed {kind} evaluation '{ev.get('run_id')}' with a subset/different evaluated source population."
                    )
    rec = {
        "kind": kind,
        "run_id": run_id,
        "packet_id": packet_id or None,
        "packet_created_at_ns": int(packet_created_at_ns or 0),
        "passed": bool(passed),
        "arm_b_tree_sha256": cur_hash,
        "bound_at_export": bool(bound_tree_sha256),
        "case_ids": norm_cids,
        "source_hashes": norm_hashes,
        "evaluated_case_ids": norm_eval_cids,
        "evaluated_source_hashes": norm_eval_hashes,
        "recorded_at": utc_now_iso(),
        "details": details or {},
    }
    evals = list(meta.get("evaluations") or [])
    evals.append(rec)
    meta["evaluations"] = evals
    write_json(meta_path, meta)
    return rec


def _init_local_git(directory: Path) -> None:
    """Initialize a standalone local git repo inside candidate dir for clean diff/rollback without touching target repo."""
    try:
        subprocess.run(["git", "-C", str(directory), "init", "-q"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(directory), "config", "user.email", "redpen@local"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(directory), "config", "user.name", "RedPen Sandbox"], check=True, capture_output=True)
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
    exclude_paths: list[str] | None = None,
) -> dict[str, Any]:
    """Create an isolated temporary sandbox with read-only arm_a_baseline and editable arm_b_candidate copies."""
    target = target_repo.expanduser().resolve()
    sb = out_dir.expanduser().resolve()
    if sb.exists() and any(sb.iterdir()):
        if not force:
            raise FileExistsError(f"Sandbox directory already exists and is non-empty: {sb} (pass --force to recreate)")
        shutil.rmtree(sb)
    sb.mkdir(parents=True, exist_ok=True)

    eff_excludes = tuple(dict.fromkeys((*_DEFAULT_EXAM_REL_EXCLUDES, *(exclude_paths or []))))
    arm_a = sb / "arm_a_baseline"
    arm_b = sb / "arm_b_candidate"
    packets_dir = sb / "packets"
    packets_dir.mkdir(parents=True, exist_ok=True)

    used_git_ref = False
    baseline_warning = None
    skipped_symlinks: list[str] = []
    excluded_exam_paths: list[str] = []
    if baseline_ref and baseline_ref.upper() != "WORKING_TREE":
        used_git_ref, excluded_exam_paths = _export_git_ref_tree(target, baseline_ref, arm_a, exclude_paths=eff_excludes)
        if not used_git_ref:
            if baseline_ref.upper() == "HEAD":
                baseline_warning = (
                    f"Target '{target}' has no valid git HEAD; fell back cleanly to WORKING_TREE snapshot."
                )
                _, skipped_symlinks, excluded_exam_paths = _copy_skill_tree(target, arm_a, exclude_paths=eff_excludes)
            else:
                raise ValueError(f"Could not export git ref '{baseline_ref}' from {target}")
    else:
        _, skipped_symlinks, excluded_exam_paths = _copy_skill_tree(target, arm_a, exclude_paths=eff_excludes)

    _copy_skill_tree(arm_a, arm_b, exclude_paths=eff_excludes)
    _init_local_git(arm_b)

    meta = {
        "schema_version": "1.1",
        "created_at": utc_now_iso(),
        "target_repo": str(target),
        "target_git_head": git_head_short(target),
        "baseline_ref": baseline_ref if used_git_ref else "WORKING_TREE",
        "arm_a_tree_sha256": compute_tree_hash(arm_a),
        "baseline_warning": baseline_warning,
        "skipped_external_symlinks": skipped_symlinks,
        "excluded_exam_paths": excluded_exam_paths,
        "exclude_paths": list(eff_excludes),
        "draft_bindings": {},
        "evaluations": [],
        "sandbox_dir": str(sb),
        "arm_a_dir": str(arm_a),
        "arm_b_dir": str(arm_b),
        "packets_dir": str(packets_dir),
    }
    write_json(sb / "sandbox_meta.json", meta)
    return meta


def _collect_rel_files(root: Path) -> set[str]:
    files, _ = _collect_rel_entries(root)
    return files


def diff_sandbox(sandbox_dir: Path, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """Compare arm_a_baseline vs arm_b_candidate in the sandbox (regular files + internal symlinks) and compute rule budget delta."""
    sb = sandbox_dir.expanduser().resolve()
    meta = json.loads((sb / "sandbox_meta.json").read_text(encoding="utf-8"))
    arm_a = Path(meta["arm_a_dir"])
    arm_b = Path(meta["arm_b_dir"])
    if meta.get("arm_a_tree_sha256") and compute_tree_hash(arm_a) != meta["arm_a_tree_sha256"]:
        raise ValueError(
            "Sandbox arm_a_baseline was tampered with after sandbox creation (refusing diff/promotion)."
        )

    files_a, links_a = _collect_rel_entries(arm_a)
    files_b, links_b = _collect_rel_entries(arm_b)
    all_a = files_a | set(links_a)
    all_b = files_b | set(links_b)
    added = sorted(all_b - all_a)
    deleted = sorted(all_a - all_b)
    modified: list[str] = []
    for rel in sorted(all_a & all_b):
        in_la, in_lb = rel in links_a, rel in links_b
        if in_la != in_lb:
            modified.append(rel)
        elif in_la and in_lb:
            if links_a[rel] != links_b[rel]:
                modified.append(rel)
        else:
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
        except Exception as exc:
            # Never turn a broken candidate (e.g. deleted SKILL.md entry file) into budget_delta=None!
            budget_delta = {
                "baseline_total_chars": None,
                "candidate_total_chars": None,
                "delta_chars": None,
                "candidate_budget_passed": False,
                "candidate_violations": [f"BUDGET_CHECK_ERROR: {exc}"],
            }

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
    expected_target: Path | None = None,
    cfg: dict[str, Any] | None = None,
    dry_run: bool = False,
    force: bool = False,
    allow_unverified: bool = False,
) -> dict[str, Any]:
    """Apply verified candidate edits from arm_b_candidate back into target_repo (enforces snapshot evaluation binding)."""
    sb = sandbox_dir.expanduser().resolve()
    meta = json.loads((sb / "sandbox_meta.json").read_text(encoding="utf-8"))
    target = Path(meta["target_repo"]).expanduser().resolve()
    if expected_target is not None and expected_target.expanduser().resolve() != target:
        raise ValueError(
            f"Target repository mismatch: --target is '{expected_target.expanduser().resolve()}', "
            f"but sandbox belongs to '{target}'."
        )
    arm_a = Path(meta["arm_a_dir"])
    arm_b = Path(meta["arm_b_dir"])
    if meta.get("arm_a_tree_sha256") and compute_tree_hash(arm_a) != meta["arm_a_tree_sha256"]:
        raise ValueError(
            "Sandbox arm_a_baseline was tampered with after sandbox creation (refusing diff/promotion)."
        )

    ext_links = _find_external_symlinks(arm_b)
    if ext_links:
        raise ValueError(f"Promotion refused: arm_b_candidate contains external/dangling symlinks: {ext_links}")

    d = diff_sandbox(sb, cfg=cfg)
    cur_hash = compute_tree_hash(arm_b)
    all_evals = list(meta.get("evaluations") or [])
    matching_evals = [e for e in all_evals if e.get("arm_b_tree_sha256") == cur_hash]
    # Enforce latest-per-gate policy ordered by (packet_created_at_ns, insertion_index) so replaying an older packet NEVER clears a newer failure!
    latest_by_kind: dict[str, tuple[tuple[int, int], dict[str, Any]]] = {}
    for idx_ev, ev in enumerate(matching_evals):
        k = str(ev.get("kind") or "unknown")
        ev_key = (int(ev.get("packet_created_at_ns") or 0), idx_ev)
        if k not in latest_by_kind or ev_key >= latest_by_kind[k][0]:
            latest_by_kind[k] = (ev_key, ev)
    latest_evals = [pair[1] for pair in latest_by_kind.values()]
    passing_evals = [ev for ev in latest_evals if ev.get("passed") is True]
    failing_evals = [ev for ev in latest_evals if ev.get("passed") is not True]

    if not allow_unverified:
        if not all_evals:
            raise ValueError(
                "Promotion refused: arm_b_candidate has no recorded verification runs. "
                "Pass --sandbox <dir> during ab-import / turing-import / audit-import before promoting "
                "(or pass --allow-unverified for an explicit manual override)."
            )
        if not matching_evals:
            raise ValueError(
                "Promotion refused: arm_b_candidate was modified AFTER its last recorded evaluation "
                f"(current tree hash {cur_hash[:12]} does not match any evaluated snapshot). Re-verify before promoting."
            )
        if failing_evals:
            raise ValueError(
                "Promotion refused: candidate snapshot has failing latest verification gate(s): "
                + ", ".join(f"{e.get('kind')}:{e.get('run_id')}" for e in failing_evals)
            )
        if not passing_evals:
            raise ValueError("Promotion refused: zero passing verification gates on current snapshot.")
        req_gates_raw = ((cfg or {}).get("governance") or {}).get("sandbox_required_gates")
        if isinstance(req_gates_raw, list) and req_gates_raw:
            required_gates = [str(g).strip() for g in req_gates_raw if str(g).strip()]
        else:
            required_gates = ["audit", "ab", "turing"]
        missing_gates = [g for g in required_gates if g not in latest_by_kind]
        if missing_gates:
            raise ValueError(
                f"Promotion refused: missing required verification gate(s) on current snapshot: {', '.join(missing_gates)} "
                f"(required: {', '.join(required_gates)}; recorded: {', '.join(sorted(latest_by_kind)) or 'none'}). "
                "Complete all required gates with --sandbox before promoting (or configure governance.sandbox_required_gates)."
            )
        # Defense-in-depth: even if sandbox_meta.json already contains a later pass, ensure its ACTUALLY EVALUATED population covered EVERY previously failed population of the same gate!
        for k, (_, latest_ev) in latest_by_kind.items():
            if latest_ev.get("passed") is True:
                lat_eval_cids = set(
                    str(c).strip()
                    for c in (latest_ev.get("evaluated_case_ids") if latest_ev.get("evaluated_case_ids") is not None else (latest_ev.get("case_ids") or []))
                    if str(c).strip()
                )
                lat_eval_hashes = set(
                    str(h).strip()
                    for h in (latest_ev.get("evaluated_source_hashes") if latest_ev.get("evaluated_source_hashes") is not None else (latest_ev.get("source_hashes") or []))
                    if str(h).strip()
                )
                for prev_ev in matching_evals:
                    if prev_ev.get("kind") == k and prev_ev.get("passed") is not True:
                        pc = set(str(c).strip() for c in (prev_ev.get("case_ids") or []) if str(c).strip()) | set(
                            str(c).strip() for c in (prev_ev.get("evaluated_case_ids") or []) if str(c).strip()
                        )
                        ph = set(str(h).strip() for h in (prev_ev.get("source_hashes") or []) if str(h).strip()) | set(
                            str(h).strip() for h in (prev_ev.get("evaluated_source_hashes") or []) if str(h).strip()
                        )
                        if (pc and not pc.issubset(lat_eval_cids)) or (ph and not ph.issubset(lat_eval_hashes)):
                            raise ValueError(
                                f"Promotion refused: latest passing {k} evaluation '{latest_ev.get('run_id')}' "
                                f"did not evaluate every previously failed case from '{prev_ev.get('run_id')}'."
                            )
        b_delta = d.get("budget_delta")
        if b_delta and b_delta.get("candidate_budget_passed") is False:
            raise ValueError(
                f"Promotion refused: candidate failed rule character budget ({b_delta.get('candidate_violations')})."
            )
        # Even without config.json, never silently allow deleting any skill entry SKILL.md (root or subdirectory)!
        if ((arm_a / "SKILL.md").is_file() and not (arm_b / "SKILL.md").is_file()) or any(
            Path(rel).name == "SKILL.md" for rel in d["deleted"]
        ):
            raise ValueError("Promotion refused: candidate deleted required entry file SKILL.md.")

    conflicts: list[str] = []
    # Check EVERY regular file AND internal symlink in arm_a vs target (honoring saved exclude_paths!) so untouched drift or symlink divergence NEVER yields an unevaluated live tree!
    eff_excludes = tuple(meta.get("exclude_paths") or _DEFAULT_EXAM_REL_EXCLUDES)
    arm_a_files, arm_a_links = _collect_rel_entries(arm_a)
    target_files, target_links = _collect_rel_entries(target, exclude_paths=eff_excludes)
    all_check_rels = sorted(
        arm_a_files | set(arm_a_links) | target_files | set(target_links) | set(d["added"]) | set(d["modified"]) | set(d["deleted"])
    )
    for rel in all_check_rels:
        t_file = target / rel
        a_file = arm_a / rel
        if rel in arm_a_links:
            if rel not in target_links or target_links[rel] != arm_a_links[rel]:
                conflicts.append(rel)
        elif rel in arm_a_files:
            if rel in target_links or not t_file.exists() or t_file.is_symlink() or not t_file.is_file():
                conflicts.append(rel)
            elif not filecmp.cmp(t_file, a_file, shallow=False):
                conflicts.append(rel)
        else:
            if t_file.exists() or t_file.is_symlink():
                conflicts.append(rel)
    conflicts = sorted(set(conflicts))

    if conflicts and not force:
        raise ValueError(
            f"Target repository diverged since sandbox creation on: {', '.join(conflicts)} "
            "(review changes or pass --force to overwrite)"
        )

    # Pre-check symlink containment across all destination paths & ancestor directories before modifying disk
    for rel in d["added"] + d["modified"]:
        src_p = arm_b / rel
        _assert_no_symlink_escape(target / rel, target, allow_leaf_symlink=src_p.is_symlink())
    for rel in d["deleted"]:
        a_p = arm_a / rel
        _assert_no_symlink_escape(target / rel, target, allow_leaf_symlink=a_p.is_symlink())

    if not dry_run:
        arm_b_res = arm_b.resolve()
        for rel in d["added"] + d["modified"]:
            src = arm_b / rel
            dst = target / rel
            if src.is_symlink():
                if not src.exists() or not _is_within(src, arm_b_res):
                    raise ValueError(f"Refusing to promote external symlink: {rel}")
                resolved_rel = src.resolve().relative_to(arm_b_res)
                dst.parent.mkdir(parents=True, exist_ok=True)
                _assert_no_symlink_escape(dst, target, allow_leaf_symlink=True)
                if dst.is_symlink() or dst.is_file():
                    dst.unlink()
                elif dst.is_dir():
                    shutil.rmtree(dst)
                rel_link = os.path.relpath(target / resolved_rel, dst.parent)
                os.symlink(rel_link, dst)
            else:
                dst.parent.mkdir(parents=True, exist_ok=True)
                _assert_no_symlink_escape(dst, target, allow_leaf_symlink=False)
                if dst.is_symlink():
                    dst.unlink()
                shutil.copy2(src, dst)
        for rel in d["deleted"]:
            dst = target / rel
            a_p = arm_a / rel
            _assert_no_symlink_escape(dst, target, allow_leaf_symlink=a_p.is_symlink())
            if dst.is_symlink() or dst.is_file():
                dst.unlink()

    status_lbl = "DRY_RUN" if dry_run else ("PROMOTED_UNVERIFIED" if (allow_unverified and not passing_evals) else "PROMOTED")
    return {
        "status": status_lbl,
        "target_repo": str(target),
        "arm_b_tree_sha256": cur_hash,
        "verified_evaluations": passing_evals,
        "added": d["added"],
        "modified": d["modified"],
        "deleted": d["deleted"],
        "conflicts_overwritten": conflicts if force else [],
    }


def clean_sandbox(sandbox_dir: Path) -> dict[str, Any]:
    """Remove a temporary RedPen sandbox directory after verifying sandbox_meta.json."""
    sb = sandbox_dir.expanduser().resolve()
    meta_file = sb / "sandbox_meta.json"
    if not meta_file.is_file():
        raise ValueError(f"Refusing to remove directory without sandbox_meta.json: {sb}")
    shutil.rmtree(sb)
    return {"status": "CLEANED", "removed": str(sb)}
