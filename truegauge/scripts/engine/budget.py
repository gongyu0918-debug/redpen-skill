"""Rule-budget telemetry and one-in-one-out diff governance."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from .common import git_show_text, resolve_path


def _collect_rule_files(target_repo: Path, rules_cfg: dict[str, Any]) -> tuple[Path, list[Path], set[Path]]:
    rules_root = resolve_path(target_repo, rules_cfg["root"])
    entry_path = (rules_root / rules_cfg["entry_file"]).resolve()
    excludes = set(rules_cfg.get("exclude_files") or [])
    core_rel = set(rules_cfg.get("core_files") or [])
    core_paths = {(rules_root / rel).resolve() for rel in core_rel}

    leaves: list[Path] = []
    leaf_glob = str(rules_cfg.get("leaf_glob") or "").strip()
    if leaf_glob:
        for p in sorted(rules_root.glob(leaf_glob)):
            if not p.is_file():
                continue
            rel = p.relative_to(rules_root).as_posix()
            if rel in excludes or p.name in excludes or p.resolve() == entry_path:
                continue
            leaves.append(p.resolve())
    return entry_path, leaves, core_paths


def check_budget(
    target_repo: Path,
    cfg: dict[str, Any],
    *,
    diff_against: str | None = None,
) -> dict[str, Any]:
    target_repo = target_repo.expanduser().resolve()
    rules_cfg = cfg["rules"]
    budget_cfg = rules_cfg["budget"]
    entry_path, leaf_paths, core_paths = _collect_rule_files(target_repo, rules_cfg)

    if not entry_path.is_file():
        raise FileNotFoundError(f"Entry rule file not found: {entry_path}")

    entry_chars = len(entry_path.read_text(encoding="utf-8"))
    leaf_stats: list[dict[str, Any]] = []
    total_chars = entry_chars
    violations: list[dict[str, Any]] = []
    advisories: list[str] = []

    entry_max = int(budget_cfg["entry_max_chars"])
    leaf_max = int(budget_cfg["leaf_max_chars"])
    core_max = int(budget_cfg["core_max_chars"]) if budget_cfg.get("core_max_chars") else leaf_max
    total_max = int(budget_cfg["total_max_chars"])
    target_total = int(budget_cfg["target_total_chars"]) if budget_cfg.get("target_total_chars") else None

    entry_rel_repo = entry_path.relative_to(target_repo).as_posix()
    if entry_chars > entry_max:
        violations.append(
            {
                "kind": "entry_over_budget",
                "file": entry_rel_repo,
                "chars": entry_chars,
                "limit": entry_max,
                "excess": entry_chars - entry_max,
            }
        )

    for lp in leaf_paths:
        chars = len(lp.read_text(encoding="utf-8"))
        total_chars += chars
        is_core = lp in core_paths
        limit = core_max if is_core else leaf_max
        rel_repo = lp.relative_to(target_repo).as_posix()
        leaf_stats.append(
            {
                "file": rel_repo,
                "chars": chars,
                "limit": limit,
                "is_core": is_core,
                "headroom": limit - chars,
            }
        )
        if chars > limit:
            violations.append(
                {
                    "kind": "core_over_budget" if is_core else "leaf_over_budget",
                    "file": rel_repo,
                    "chars": chars,
                    "limit": limit,
                    "excess": chars - limit,
                }
            )

    if total_chars > total_max:
        violations.append(
            {
                "kind": "total_over_budget",
                "file": "<total>",
                "chars": total_chars,
                "limit": total_max,
                "excess": total_chars - total_max,
            }
        )

    if target_total is not None and total_chars > target_total:
        advisories.append(
            f"Total chars {total_chars} exceeds compaction target {target_total} (+{total_chars - target_total}c); enforce one-in-one-out."
        )

    diff_summary: dict[str, Any] | None = None
    if diff_against:
        all_files = [entry_path] + leaf_paths
        base_total = 0
        per_file_delta: list[dict[str, Any]] = []
        for fp in all_files:
            rel_repo = fp.relative_to(target_repo).as_posix()
            cur_c = len(fp.read_text(encoding="utf-8"))
            old_txt = git_show_text(target_repo, diff_against, rel_repo)
            old_c = len(old_txt) if old_txt is not None else 0
            base_total += old_c
            delta = cur_c - old_c
            if delta != 0:
                per_file_delta.append({"file": rel_repo, "before": old_c, "after": cur_c, "delta": delta})
        net_delta = total_chars - base_total
        one_in_one_out_violated = False
        if target_total is not None and total_chars > target_total and net_delta > 0:
            one_in_one_out_violated = True
            violations.append(
                {
                    "kind": "one_in_one_out_violation",
                    "file": "<total>",
                    "chars": total_chars,
                    "limit": target_total,
                    "excess": net_delta,
                }
            )
        diff_summary = {
            "base_ref": diff_against,
            "base_total_chars": base_total,
            "current_total_chars": total_chars,
            "net_delta_chars": net_delta,
            "one_in_one_out_violated": one_in_one_out_violated,
            "changed_files": sorted(per_file_delta, key=lambda x: -abs(x["delta"])),
        }

    top_leaves = sorted(leaf_stats, key=lambda x: -x["chars"])[:8]
    return {
        "skill_name": cfg["skill_name"],
        "passed": len(violations) == 0,
        "entry": {"file": entry_rel_repo, "chars": entry_chars, "limit": entry_max, "headroom": entry_max - entry_chars},
        "leaf_count": len(leaf_stats),
        "avg_leaf_chars": round(sum(x["chars"] for x in leaf_stats) / max(1, len(leaf_stats))),
        "total_chars": total_chars,
        "total_max_chars": total_max,
        "target_total_chars": target_total,
        "total_headroom": total_max - total_chars,
        "top_leaves": top_leaves,
        "violations": violations,
        "advisories": advisories,
        "diff": diff_summary,
    }
