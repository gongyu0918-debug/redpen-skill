"""Shared offline utilities for TrueGauge (sidecar state isolation, tolerant host-output parsing, multi-judge specs)."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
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
    "calibration_max_fpr": 0.10,
    "calibration_allow_clean_p0": False,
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


def get_user_state_home() -> Path:
    env_home = os.environ.get("TRUEGAUGE_HOME", "").strip()
    if env_home:
        return Path(env_home).expanduser().resolve()
    return Path.home() / ".config" / "truegauge"


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def slugify_name(raw: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9_\-\u4e00-\u9fff]+", "-", raw.strip()).strip("-")
    return s or "skill"


def infer_family_from_judge_id(judge_id: str) -> str:
    """Derive a clean family identifier from a host judge label when @family is omitted."""
    low = (judge_id or "").strip().lower()
    if not low:
        return "host"
    for prefix, fam in (
        ("carbon", "gemini_carbon"),
        ("neon", "gemini_neon"),
        ("helium", "gemini_helium"),
        ("hydrogen", "gemini_hydrogen"),
        ("gemini", "google"),
        ("claude", "anthropic"),
        ("opus", "anthropic"),
        ("sonnet", "anthropic"),
        ("haiku", "anthropic"),
        ("codex", "openai"),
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
    """Parse repeatable `judge@family=path` / `judge=path` / `path` specs plus optional legacy single-file flags."""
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
            jid = default_id if len(raw_items) == 1 else f"{default_id}_{idx}"
            fam = default_family.strip() if (default_family and default_family.strip()) else infer_family_from_judge_id(jid)
        out.append((jid, fam, path))
    return out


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
    """Resolve active state dir: explicit --config parent, in-repo .truegauge/, or sidecar profile."""
    if config_path is not None:
        cp = config_path.expanduser().resolve()
        return cp.parent if cp.name == "config.json" else cp
    target_resolved = target_repo.expanduser().resolve()
    in_repo = target_resolved / ".truegauge"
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
    return target_resolved / ".truegauge"


def resolve_state_path(target_repo: Path, state_dir: Path, raw: str) -> Path:
    """Resolve paths referenced in config.json: absolute, .truegauge-relative, state-relative, or repo-relative."""
    p = Path(raw).expanduser()
    if p.is_absolute():
        return p
    if raw.startswith(".truegauge/"):
        return (state_dir / raw[len(".truegauge/") :]).resolve()
    cand_state = (state_dir / raw).resolve()
    if cand_state.exists():
        return cand_state
    return (target_repo.expanduser().resolve() / raw).resolve()


def load_config(target_repo: Path, *, config_path: Path | None = None) -> dict[str, Any]:
    state_dir = state_dir_for_target(target_repo, config_path=config_path)
    cfg_path = state_dir / "config.json"
    if not cfg_path.is_file():
        raise FileNotFoundError(
            f"TrueGauge config not found in {target_repo}/.truegauge/ or sidecar profiles. "
            "Run `truegauge.py --target <repo> init` first."
        )
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    gov = dict(DEFAULT_GOVERNANCE)
    gov.update(cfg.get("governance") or {})
    cfg["governance"] = gov
    cfg["_state_dir"] = str(state_dir)
    cfg["_config_path"] = str(cfg_path)
    cfg["_storage_mode"] = "in_repo" if state_dir == (target_repo.expanduser().resolve() / ".truegauge") else "sidecar"
    return cfg


def load_rubric(target_repo: Path, cfg: dict[str, Any], rubric_path: Path | None = None) -> dict[str, Any]:
    state_dir = Path(cfg.get("_state_dir") or state_dir_for_target(target_repo))
    path = rubric_path if rubric_path is not None else resolve_state_path(target_repo, state_dir, cfg["rubric"]["path"])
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
        # Unwrap host CLI JSON envelopes (e.g. {"type":"result","result":"```json [...]```"})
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
    """Tolerantly extract a list of verdict/brief dicts from any host agent output (raw JSON, fences, prose, or NDJSON)."""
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

    # 2. Markdown code fences (prefer last matching fence)
    for block in reversed(re.findall(r"```(?:json)?\s*([\s\S]*?)```", text, flags=re.I)):
        b = block.strip()
        if not b:
            continue
        try:
            parsed = json.loads(b)
            _consider(_extract_rows_from_obj(parsed, depth=_depth))
        except json.JSONDecodeError:
            continue
    if best_score[0] > 0:
        return best

    # 3. NDJSON lines (e.g. CLI --format json event streams)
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
        if best_score[0] > 0:
            return best

    # 4. Scan embedded JSON arrays / objects with raw_decode (survives [notes] in surrounding prose)
    decoder = json.JSONDecoder()
    for idx, ch in enumerate(text):
        if ch not in "[{":
            continue
        try:
            parsed, _ = decoder.raw_decode(text, idx)
        except json.JSONDecodeError:
            continue
        _consider(_extract_rows_from_obj(parsed, depth=_depth))

    return best


def load_json_rows_tolerant(path: Path) -> list[dict[str, Any]]:
    """Load a JSON array or wrapper from raw host-agent output (handles prose, markdown fences, envelopes & NDJSON)."""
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
    proc = subprocess.run(
        ["git", "-C", str(target_repo), "show", f"{git_ref}:{rel_posix_path}"],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if proc.returncode != 0:
        return None
    return proc.stdout
