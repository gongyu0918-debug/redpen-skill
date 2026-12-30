"""Shared offline utilities for RedPen (sidecar isolation, tolerant host-output parsing, shard merging)."""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True

from collections import OrderedDict
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import secrets
import subprocess
from typing import Any

SEVERITY_RANK = {"P2": 1, "P1": 2, "P0": 3}
VALID_SEVERITIES = {"P0", "P1", "P2"}
VALID_VERDICTS = {"PASS", "CONDITIONAL_PASS", "FAIL"}
VALID_REVIEW_MODES = {"checklist", "open"}
VALID_CARRIERS = {
    "L1_engine_or_script",
    "L2_domain_leaf",
    "L3_core_rule",
    "ignore",
    "renderer_artifact",
}
DEFAULT_GOVERNANCE: dict[str, Any] = {
    "calibration_min_recall": 0.80,
    "calibration_min_hard_miss_recall": 0.70,
    "calibration_require_hard_human_miss": False,
    "calibration_max_fpr": 0.10,
    "calibration_max_clean_redpen_churn": 0.08,
    "calibration_min_coverage": 0.95,
    "calibration_min_rubric_match": 0.50,
    "calibration_allow_clean_p0": False,
    "calibration_block_length_distortion": True,
    "calibration_require_tier_monotonicity": True,
    "outer_loop_scissor_pass_rate": 0.90,
    "outer_loop_scissor_turing_max": 0.25,
    "outer_loop_watchlist_ready_threshold": 3,
    "outer_loop_min_sealed_docs": 6,
    "open_strictness": "auto",
    "stop_signal_max_redpen_rate": 0.20,
    "stop_signal_min_turing_fool_rate": 0.35,
    "sandbox_required_gates": ["audit", "ab", "turing"],
    "min_turing_fool_rate": 0.25,
    "require_gvg_for_sandbox": True,
    "watchlist_min_genres": 2,
    "watchlist_min_families": 2,
    "recurrence_alert_rounds": 2,
    "stop_signal_clean_rounds": 2,
}

_ROW_SIGNAL_KEYS = {
    "case_id",
    "pair_id",
    "item_id",
    "verdict",
    "human_pick",
    "winner",
    "dirty_brief",
    "draft",
}
_CAL_TOKEN_RE = re.compile(r"(?:^|[-_])cal(?:$|[-_])", re.I)
_RETEST_TOKEN_RE = re.compile(r"(?:^|[-_])(?:retest|converged|smoke|fix)(?:$|[-_])", re.I)


def get_user_state_home() -> Path:
    env_home = os.environ.get("REDPEN_HOME", "").strip()
    if env_home:
        return Path(env_home).expanduser().resolve()
    return Path.home() / ".config" / "redpen"


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def make_run_id(prefix: str) -> str:
    """Generate a collision-free UTC timestamped run ID so same-day runs never overwrite each other."""
    stamp = utc_now_iso().replace("-", "").replace(":", "")
    return f"{prefix}-{stamp}-{secrets.token_hex(2)}"


def make_packet_id(kind: str) -> str:
    stamp = utc_now_iso().replace("-", "").replace(":", "")
    return f"{kind}-{stamp}-{secrets.token_hex(3)}"


def is_calibration_run_dir(run_dir: Path) -> bool:
    """Detect whether a recorded run directory is a calibration run (by artifact/metadata, not naive substring)."""
    if any(run_dir.glob("calibration_summary_*.json")):
        return True
    sum_p = run_dir / "draft_audit_summary.json"
    if sum_p.is_file():
        try:
            obj = json.loads(sum_p.read_text(encoding="utf-8"))
            if obj.get("run_type") == "calibration":
                return True
            if obj.get("run_type") == "audit":
                return False
        except Exception:
            pass
    return bool(_CAL_TOKEN_RE.search(run_dir.name))


def is_retest_run_id(run_id: str) -> bool:
    """Detect retest/smoke/fix runs using token boundaries (avoids matching 'prefix-01' or 'fixture')."""
    return bool(_RETEST_TOKEN_RE.search(run_id or ""))


_PLACEHOLDER_EVIDENCE = {
    "ok", "okay", "n/a", "na", "none", "null", "nil", "tbd", "todo",
    "pass", "fail", "good", "bad", "same", "unsure", "tie", "yes", "no",
}
_MEANINGFUL_CHAR_RE = re.compile(r"[A-Za-z0-9\u4e00-\u9fff]")


def is_substantive_text(val: Any, *, min_chars: int = 4, min_cjk: int = 2) -> tuple[bool, str]:
    """Require a genuine str with real alphanumeric/CJK content (rejects non-strings, placeholders like '...'/'ok'/'N/A')."""
    if not isinstance(val, str):
        return False, ""
    s = val.strip()
    if not s or s.lower() in _PLACEHOLDER_EVIDENCE:
        return False, ""
    cjk_n = len(re.findall(r"[\u4e00-\u9fff]", s))
    alnum_n = len(_MEANINGFUL_CHAR_RE.findall(s))
    if cjk_n >= min_cjk:
        return True, s
    if alnum_n >= min_chars:
        return True, s
    return False, ""


def parse_bool_strict(val: Any, *, default: bool = False) -> bool:
    """Safely parse boolean flags without Python's bool('false') == True trap."""
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return bool(val)
    if isinstance(val, str):
        low = val.strip().lower()
        if low in ("true", "1", "yes", "y"):
            return True
        if low in ("false", "0", "no", "n", ""):
            return False
    return default


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def canonical_text_hash(text: str) -> str:
    """Whitespace-normalized short SHA-256 content fingerprint for cross-run freshness detection."""
    norm = re.sub(r"\s+", " ", (text or "").strip())
    return sha256_text(norm)[:16]


def run_timestamp_key(run_dir: Path) -> str:
    """Return chronological ISO timestamp for a run directory (prefers recorded_at over mtime/dirname)."""
    for cand in ("draft_audit_summary.json", "turing_summary.json", "reconstruct_summary.json", "gold_vs_gold_summary.json"):
        p = run_dir / cand
        if p.is_file():
            try:
                rec_at = str(json.loads(p.read_text(encoding="utf-8")).get("recorded_at") or "").strip()
                if rec_at:
                    return rec_at
            except Exception:
                pass
    for p in sorted(run_dir.glob("calibration_summary_*.json")):
        try:
            rec_at = str(json.loads(p.read_text(encoding="utf-8")).get("recorded_at") or "").strip()
            if rec_at:
                return rec_at
        except Exception:
            pass
    try:
        ts = datetime.fromtimestamp(run_dir.stat().st_mtime, tz=timezone.utc).replace(microsecond=0)
        return ts.isoformat().replace("+00:00", "Z")
    except Exception:
        return run_dir.name


def slugify_name(raw: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9_\-\u4e00-\u9fff]+", "-", raw.strip()).strip("-")
    return s or "skill"


def infer_family_from_judge_id(judge_id: str) -> str:
    """Derive a clean family identifier from a host judge label when @family is omitted."""
    low = (judge_id or "").strip().lower()
    if not low:
        return "host"
    for prefix, fam in (
        ("carbon", "google"),
        ("neon", "google"),
        ("helium", "google"),
        ("hydrogen", "google"),
        ("gemini", "google"),
        ("claude", "anthropic"),
        ("opus", "anthropic"),
        ("sonnet", "anthropic"),
        ("haiku", "anthropic"),
        ("codex", "openai"),
        ("astra", "openai"),
        ("gpt", "openai"),
        ("o3", "openai"),
        ("o4", "openai"),
        ("deepseek", "deepseek"),
        ("dsh", "deepseek"),
        ("glm", "zhipu"),
        ("kimi", "moonshot"),
        ("qwen", "qwen"),
        ("minimax", "minimax"),
    ):
        if prefix in low:
            return fam
    return re.sub(r"[^a-z0-9_]+", "_", low).strip("_") or "host"


def parse_verdict_specs(
    specs: list[str] | None = None,
    *,
    single_path: str = "",
    default_id: str = "host_judge",
    default_family: str = "",
) -> list[tuple[str, str, Path]]:
    """Parse repeatable `judge@family=path` / `judge=path` / `path` specs plus optional single-file flags."""
    out: list[tuple[str, str, Path]] = []
    raw_items: list[str] = []
    for item in specs or []:
        if item and item.strip():
            raw_items.append(item.strip())
    if single_path and single_path.strip():
        raw_items.append(single_path.strip())

    for idx, raw in enumerate(raw_items, 1):
        if "=" in raw:
            lhs, rhs = raw.split("=", 1)
            lhs = lhs.strip()
            path = Path(rhs.strip()).expanduser().resolve()
            if "@" in lhs:
                jid, fam = lhs.split("@", 1)
                jid = jid.strip() or f"{default_id}_{idx}"
                fam = fam.strip() or infer_family_from_judge_id(jid)
            else:
                jid = lhs or f"{default_id}_{idx}"
                fam = infer_family_from_judge_id(jid)
        else:
            path = Path(raw).expanduser().resolve()
            jid = default_id
            fam = default_family.strip() if (default_family and default_family.strip()) else infer_family_from_judge_id(jid)
        out.append((jid, fam, path))
    return out


def group_verdict_sources(
    sources: list[tuple[str, str, Path]],
) -> list[tuple[str, str, list[Path]]]:
    """Group multiple shard verdict files belonging to the same judge_id while preserving order."""
    grouped: OrderedDict[str, tuple[str, list[Path]]] = OrderedDict()
    for jid, fam, path in sources:
        if jid not in grouped:
            grouped[jid] = (fam, [path])
        else:
            grouped[jid][1].append(path)
    return [(jid, fam, paths) for jid, (fam, paths) in grouped.items()]


def wilson_ci_95(successes: int, total: int) -> list[float]:
    """Exact 95% Wilson score confidence interval [low, high]."""
    if total <= 0:
        return [0.0, 1.0]
    z = 1.959963984540054
    p = successes / total
    z2 = z * z
    denom = 1.0 + z2 / total
    center = (p + z2 / (2.0 * total)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + z2 / (4.0 * total)) / total)) / denom
    return [round(max(0.0, center - half), 4), round(min(1.0, center + half), 4)]


def resolve_path(base_dir: Path, raw: str) -> Path:
    p = Path(raw).expanduser()
    if p.is_absolute():
        return p
    return (base_dir / p).resolve()


def sidecar_dir_for_repo(target_repo: Path, skill_name: str | None = None) -> Path:
    name = slugify_name(skill_name or target_repo.expanduser().resolve().name)
    return get_user_state_home() / "profiles" / name


def state_dir_for_target(target_repo: Path, *, config_path: Path | None = None) -> Path:
    """Resolve active state dir: explicit --config parent, in-repo .redpen/, or sidecar profile."""
    if config_path is not None:
        cp = config_path.expanduser().resolve()
        return cp.parent if cp.name == "config.json" else cp
    target_resolved = target_repo.expanduser().resolve()
    in_repo = target_resolved / ".redpen"
    if (in_repo / "config.json").is_file():
        return in_repo
    target_str = str(target_resolved)
    profiles_root = get_user_state_home() / "profiles"
    if profiles_root.is_dir():
        for cand in sorted(profiles_root.glob("*/config.json")):
            try:
                data = json.loads(cand.read_text(encoding="utf-8"))
                if data.get("target_repo") and str(Path(data["target_repo"]).expanduser().resolve()) == target_str:
                    return cand.parent
            except Exception:
                continue
    return target_resolved / ".redpen"


def resolve_state_path(
    target_repo: Path,
    state_dir: Path,
    raw: str,
    *,
    prefer_state: bool = False,
) -> Path:
    """Resolve paths referenced in config.json: absolute, .redpen/.flywheel-relative, state-relative, or repo-relative."""
    p = Path(raw).expanduser()
    if p.is_absolute():
        return p
    if raw.startswith(".redpen/"):
        return (state_dir / raw[len(".redpen/") :]).resolve()
    if raw.startswith(".flywheel/"):
        return (state_dir / raw[len(".flywheel/") :]).resolve()
    cand_state = (state_dir / raw).resolve()
    if prefer_state or cand_state.exists():
        return cand_state
    return (target_repo.expanduser().resolve() / raw).resolve()


def resolve_cli_input_path(target_repo: Path, state_dir: Path, raw: str) -> Path:
    """Resolve user-supplied CLI paths: check $PWD-relative / absolute FIRST, then state_dir, then target_repo."""
    p = Path(raw).expanduser()
    if p.is_absolute():
        return p
    cwd_cand = p.resolve()
    if cwd_cand.exists():
        return cwd_cand
    return resolve_state_path(target_repo, state_dir, raw)


def packet_private_dir(state_dir: Path, packet_id: str) -> Path:
    """Private answer-key storage strictly inside external state_dir (never inside blind --out-dir or sandbox)."""
    return state_dir / "packets" / packet_id


def write_packet_index(
    state_dir: Path,
    packet_id: str,
    *,
    packet_type: str,
    out_dir: Path,
    item_count: int,
    shard_count: int,
    shard_files: list[str] | None = None,
    extra: dict[str, Any] | None = None,
) -> Path:
    """Record non-secret packet tracking metadata in state_dir/packets/<id>/packet_index.json for status routing."""
    payload: dict[str, Any] = {
        "schema_version": "1.0",
        "packet_id": packet_id,
        "packet_type": packet_type,
        "created_at": utc_now_iso(),
        "out_dir": str(out_dir.expanduser().resolve()),
        "item_count": int(item_count),
        "shard_count": int(shard_count),
        "shard_files": list(shard_files or []),
    }
    if extra:
        payload.update(extra)
    idx_path = packet_private_dir(state_dir, packet_id) / "packet_index.json"
    write_json(idx_path, payload)
    return idx_path


def resolve_packet_id(packet_dir: Path) -> str:
    """Extract packet_id from packet_ref.json inside packet_dir, blind/, or blind_checklist/."""
    for ref_cand in (
        packet_dir / "packet_ref.json",
        packet_dir / "blind" / "packet_ref.json",
        packet_dir / "blind_checklist" / "packet_ref.json",
    ):
        if ref_cand.is_file():
            try:
                ref = json.loads(ref_cand.read_text(encoding="utf-8"))
                pid = str(ref.get("packet_id") or "").strip()
                if pid:
                    return pid
            except Exception:
                pass
    return ""


def mark_packet_imported(
    state_dir: Path,
    packet_dir: Path,
    *,
    packet_type: str,
    run_id: str,
    complete: bool = True,
) -> Path | None:
    """Stamp state_dir/packets/<id>/imported.json so `status` knows whether an exported packet is finished."""
    pid = resolve_packet_id(packet_dir)
    if not pid:
        return None
    priv_dir = packet_private_dir(state_dir, pid)
    if not priv_dir.is_dir():
        return None
    imp_path = priv_dir / "imported.json"
    write_json(
        imp_path,
        {
            "packet_id": pid,
            "packet_type": packet_type,
            "run_id": run_id,
            "imported_at": utc_now_iso(),
            "complete": bool(complete),
        },
    )
    return imp_path


def resolve_packet_key_file(
    state_dir: Path,
    packet_dir: Path,
    filename: str,
    *,
    allow_legacy: bool = False,
) -> Path:
    """Locate authoritative private answer key via packet_ref.json -> state_dir/packets/<id>/ (refuses forged packet-local keys by default)."""
    for ref_cand in (
        packet_dir / "packet_ref.json",
        packet_dir / "blind" / "packet_ref.json",
        packet_dir / "blind_checklist" / "packet_ref.json",
    ):
        if ref_cand.is_file():
            try:
                ref = json.loads(ref_cand.read_text(encoding="utf-8"))
                pid = str(ref.get("packet_id") or "").strip()
                if pid and "/" not in pid and "\\" not in pid and ".." not in pid:
                    pdir = packet_private_dir(state_dir, pid)
                    cand = pdir / filename
                    idx_p = pdir / "packet_index.json"
                    if cand.is_file() and idx_p.is_file():
                        idx_obj = json.loads(idx_p.read_text(encoding="utf-8"))
                        key_obj = json.loads(cand.read_text(encoding="utf-8"))
                        if str(idx_obj.get("packet_id") or "").strip() != pid:
                            raise ValueError(f"Packet index identity mismatch for '{pid}'.")
                        if str(key_obj.get("packet_id") or "").strip() != pid:
                            raise ValueError(f"Private key identity mismatch for '{pid}'.")
                        return cand
            except ValueError:
                raise
            except Exception:
                pass
    if allow_legacy:
        for legacy in (packet_dir / "private" / filename, packet_dir / filename):
            if legacy.is_file():
                return legacy
    raise FileNotFoundError(
        f"Authoritative private packet key '{filename}' not found in state_dir/packets/ via packet_ref.json for {packet_dir}"
    )


def load_config(target_repo: Path, *, config_path: Path | None = None) -> dict[str, Any]:
    state_dir = state_dir_for_target(target_repo, config_path=config_path)
    cfg_path = state_dir / "config.json"
    if not cfg_path.is_file():
        raise FileNotFoundError(
            f"RedPen config not found in {target_repo}/.redpen/ or sidecar profiles. "
            "Run `redpen.py --target <repo> init` first."
        )
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    gov = dict(DEFAULT_GOVERNANCE)
    gov.update(cfg.get("governance") or {})
    cfg["governance"] = gov
    cfg["_state_dir"] = str(state_dir)
    cfg["_config_path"] = str(cfg_path)
    cfg["_storage_mode"] = "in_repo" if state_dir == (target_repo.expanduser().resolve() / ".redpen") else "sidecar"
    return cfg


def load_rubric(target_repo: Path, cfg: dict[str, Any], rubric_path: Path | None = None) -> dict[str, Any]:
    state_dir = Path(cfg.get("_state_dir") or state_dir_for_target(target_repo))
    if rubric_path is not None:
        path = resolve_cli_input_path(target_repo, state_dir, str(rubric_path))
    else:
        path = resolve_state_path(target_repo, state_dir, cfg["rubric"]["path"])
    if not path.is_file():
        raise FileNotFoundError(f"Rubric file not found: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def rubric_item_map(rubric_data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {item["id"]: item for item in rubric_data.get("items", [])}


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for idx, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        s = raw.strip()
        if not s:
            continue
        try:
            obj = json.loads(s)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path}:{idx} invalid JSON: {exc}") from exc
        if not isinstance(obj, dict):
            raise ValueError(f"{path}:{idx} expected JSON object")
        rows.append(obj)
    return rows


def _score_rows(rows: list[dict[str, Any]]) -> tuple[int, int]:
    """Score candidate row lists so we prefer verdict/brief arrays over incidental metadata."""
    if not rows:
        return (0, 0)
    signal_hits = sum(1 for r in rows if any(k in r for k in _ROW_SIGNAL_KEYS))
    return (signal_hits, len(rows))


def _extract_rows_from_obj(obj: Any, *, depth: int = 0) -> list[dict[str, Any]]:
    if depth > 4:
        return []
    if isinstance(obj, list):
        dicts = [x for x in obj if isinstance(x, dict)]
        if dicts and _score_rows(dicts)[0] > 0:
            return dicts
        for x in reversed(obj):
            if isinstance(x, dict):
                sub = _extract_rows_from_obj(x, depth=depth + 1)
                if sub and _score_rows(sub)[0] > 0:
                    return sub
        return dicts
    if isinstance(obj, dict):
        for k in ("verdicts", "items", "results", "briefs", "cases", "drafts"):
            val = obj.get(k)
            if isinstance(val, list):
                dicts = [x for x in val if isinstance(x, dict)]
                if dicts:
                    return dicts
        if any(k in obj for k in _ROW_SIGNAL_KEYS):
            return [obj]
        for k in ("result", "content", "text", "output", "message", "part", "response"):
            val = obj.get(k)
            if isinstance(val, str) and val.strip():
                sub = extract_json_rows_from_text(val, _depth=depth + 1)
                if sub and _score_rows(sub)[0] > 0:
                    return sub
            elif isinstance(val, (dict, list)):
                sub = _extract_rows_from_obj(val, depth=depth + 1)
                if sub and _score_rows(sub)[0] > 0:
                    return sub
        return [obj]
    return []


def extract_json_rows_from_text(raw: str, *, _depth: int = 0) -> list[dict[str, Any]]:
    """Tolerantly extract verdict/brief dicts from raw JSON, fences, prose, envelopes, NDJSON, or truncated arrays."""
    text = (raw or "").strip()
    if not text or _depth > 4:
        return []

    best: list[dict[str, Any]] = []
    best_score = (-1, -1)

    def _consider(rows: list[dict[str, Any]]) -> None:
        nonlocal best, best_score
        if not rows:
            return
        sc = _score_rows(rows)
        if sc > best_score:
            best = rows
            best_score = sc

    # 1. Whole-document JSON
    try:
        parsed = json.loads(text)
        _consider(_extract_rows_from_obj(parsed, depth=_depth))
        if best_score[0] > 0:
            return best
    except json.JSONDecodeError:
        pass

    # 2. Markdown code fences (collect best fence; do NOT return early in case a later fence was truncated)
    for block in reversed(re.findall(r"```(?:json)?\s*([\s\S]*?)```", text, flags=re.I)):
        b = block.strip()
        if not b:
            continue
        try:
            parsed = json.loads(b)
            _consider(_extract_rows_from_obj(parsed, depth=_depth))
        except json.JSONDecodeError:
            continue

    # 3. NDJSON event streams (collect rows; do NOT return early in case input is a truncated compact array)
    nd_lines = [ln.strip() for ln in text.splitlines() if ln.strip().startswith("{") and ln.strip().endswith("}")]
    if nd_lines:
        direct_rows: list[dict[str, Any]] = []
        for ln in nd_lines:
            try:
                obj = json.loads(ln)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                if any(k in obj for k in _ROW_SIGNAL_KEYS):
                    direct_rows.append(obj)
                else:
                    _consider(_extract_rows_from_obj(obj, depth=_depth + 1))
        if direct_rows:
            _consider(direct_rows)

    # 4. Scan embedded JSON arrays & non-overlapping top-level objects (recovers truncated pretty or compact arrays!)
    decoder = json.JSONDecoder()
    idx = 0
    n = len(text)
    collected_dicts: list[dict[str, Any]] = []
    while idx < n:
        ch = text[idx]
        if ch not in "[{":
            idx += 1
            continue
        try:
            parsed, end_idx = decoder.raw_decode(text, idx)
        except json.JSONDecodeError:
            idx += 1
            continue
        extracted = _extract_rows_from_obj(parsed, depth=_depth)
        if isinstance(parsed, list):
            _consider(extracted)
        elif isinstance(parsed, dict):
            if len(extracted) > 1:
                _consider(extracted)
            elif len(extracted) == 1 and any(k in extracted[0] for k in _ROW_SIGNAL_KEYS):
                collected_dicts.append(extracted[0])
            else:
                _consider(extracted)
        idx = max(idx + 1, end_idx)

    if collected_dicts:
        _consider(collected_dicts)
    return best


def load_json_rows_tolerant(path: Path) -> list[dict[str, Any]]:
    """Load a JSON array or wrapper from raw host-agent output (handles prose, fences, envelopes, NDJSON & truncation)."""
    raw = path.read_text(encoding="utf-8").strip()
    if not raw:
        return []
    rows = extract_json_rows_from_text(raw)
    if rows:
        return rows
    raise ValueError(f"Could not extract a JSON array or object from {path}")


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def append_jsonl(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def git_head_short(target_repo: Path) -> str:
    try:
        out = subprocess.check_output(
            ["git", "-C", str(target_repo), "rev-parse", "--short", "HEAD"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        return out or "unknown"
    except Exception:
        return "unknown"


def git_show_text(target_repo: Path, git_ref: str, rel_posix_path: str) -> str | None:
    """Read a file at git_ref relative to target_repo (uses ./ prefix so subdirectory targets resolve correctly)."""
    rel = rel_posix_path.lstrip("/")
    if not rel.startswith("./"):
        rel = f"./{rel}"
    proc = subprocess.run(
        ["git", "-C", str(target_repo), "show", f"{git_ref}:{rel}"],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if proc.returncode != 0:
        return None
    return proc.stdout
