"""Zero-dependency LLM runner for TrueGauge.

Supports:
1. Standard OpenAI-compatible HTTP APIs (`openai:<model>` or configured aliases in models.json)
   — works with OpenAI, DeepSeek, Moonshot/Kimi, DashScope/Qwen, OpenRouter, Ollama, vLLM, etc.
2. Standard Anthropic-compatible HTTP APIs (`anthropic:<model>`)
3. Local offline-safe CLI tools (`codex:<model>`, `claude:<model>`, `gemini:<model>`, or custom `cli` aliases)

Configuration file (optional):
    $TRUEGAUGE_MODELS_CONFIG or ~/.config/truegauge/models.json
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile
import time
from typing import Any
import urllib.error
import urllib.request

from .common import get_user_state_home

PREMIUM_FAMILIES = {"openai", "anthropic", "google"}

_PROVIDER_ERR_RE = re.compile(
    r"(?:^ERROR:|HTTP\s+(?:401|403|429|500|502|503|504)|The provider denied access|"
    r"has no endpoint url configured|The provider failed to complete|Max turns \(\d+\) exceeded)",
    re.I,
)

_REFUSAL_RE = re.compile(
    r"(?:我(?:无法|不能)(?:处理|完成|审校|审理|评审|回答)|不在我可(?:审校|处理|评析)|"
    r"属于我不能处理的内容范围|违反.*内容规范|cannot\s+(?:assist|comply|process|review).*policy)",
    re.I,
)


def is_provider_error(text: str) -> bool:
    return bool(_PROVIDER_ERR_RE.search(text or ""))


def is_policy_refusal(text: str) -> bool:
    return bool(_REFUSAL_RE.search(text or ""))


def _models_config_path() -> Path:
    env_p = os.environ.get("TRUEGAUGE_MODELS_CONFIG", "").strip()
    if env_p:
        return Path(env_p).expanduser().resolve()
    return get_user_state_home() / "models.json"


def load_models_registry(config_path: Path | None = None) -> dict[str, dict[str, Any]]:
    """Load optional user model aliases from models.json."""
    p = config_path if config_path is not None else _models_config_path()
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        models = data.get("models") if isinstance(data, dict) and isinstance(data.get("models"), dict) else data
        if isinstance(models, dict):
            return {str(k): v for k, v in models.items() if isinstance(v, dict)}
    except Exception:
        return {}
    return {}


def _infer_family(model_id: str, fallback: str = "openai") -> str:
    low = (model_id or "").lower()
    for token, fam in (
        ("claude", "anthropic"),
        ("gemini", "google"),
        ("deepseek", "deepseek"),
        ("qwen", "qwen"),
        ("kimi", "kimi"),
        ("moonshot", "kimi"),
        ("glm", "glm"),
        ("llama", "meta"),
        ("mistral", "mistral"),
        ("gpt", "openai"),
        ("o1", "openai"),
        ("o3", "openai"),
        ("o4", "openai"),
    ):
        if token in low:
            return fam
    return fallback


def resolve_model_entry(model_spec: str, *, registry: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """Resolve model alias or prefixed spec into a normalized execution config dict.

    Accepted formats:
      - Registered alias in models.json (e.g. `judge-fast`, `deepseek`)
      - `openai:<model_id>` (OpenAI-compatible Chat Completions API)
      - `anthropic:<model_id>` (Anthropic Messages API)
      - `codex:<model_id>` or `codex:<model_id>@<effort>` (Codex CLI, web_search disabled)
      - `claude:<model_id>` (Claude Code CLI)
      - `gemini:<model_id>` (Gemini CLI)
      - Bare `<model_id>` (defaults to OpenAI-compatible API)
    """
    reg = registry if registry is not None else load_models_registry()
    if model_spec in reg:
        raw = dict(reg[model_spec])
        backend = str(raw.get("backend") or "openai").strip().lower()
        model_id = str(raw.get("model") or raw.get("model_id") or model_spec).strip()
        family = str(raw.get("family") or _infer_family(model_id, backend)).strip().lower()
        tier = str(raw.get("tier") or ("premium" if family in PREMIUM_FAMILIES else "standard")).strip().lower()
        return {**raw, "alias": model_spec, "backend": backend, "model": model_id, "family": family, "tier": tier}

    if ":" in model_spec:
        prefix, rest = model_spec.split(":", 1)
        pref = prefix.strip().lower()
        mid = rest.strip()
        if pref in ("openai", "openai-compatible", "oai"):
            mid = mid or os.environ.get("OPENAI_MODEL", "gpt-4.1")
            fam = _infer_family(mid, "openai")
            return {
                "alias": model_spec,
                "backend": "openai",
                "model": mid,
                "family": fam,
                "tier": "premium" if fam in PREMIUM_FAMILIES else "standard",
            }
        if pref == "anthropic":
            mid = mid or os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-4-5")
            return {"alias": model_spec, "backend": "anthropic", "model": mid, "family": "anthropic", "tier": "premium"}
        if pref == "codex":
            mid = mid or "o3@medium"
            return {"alias": model_spec, "backend": "codex", "model": mid, "family": "openai", "tier": "premium"}
        if pref == "claude":
            mid = mid or "sonnet"
            return {"alias": model_spec, "backend": "claude", "model": mid, "family": "anthropic", "tier": "premium"}
        if pref == "gemini":
            mid = mid or "gemini-2.5-pro"
            return {"alias": model_spec, "backend": "gemini", "model": mid, "family": "google", "tier": "premium"}
        if pref == "cli":
            cmd_parts = shlex.split(mid)
            return {
                "alias": model_spec,
                "backend": "cli",
                "model": cmd_parts[0] if cmd_parts else "cli",
                "command": cmd_parts,
                "family": "custom",
                "tier": "standard",
            }

    fam = _infer_family(model_spec, "openai")
    return {
        "alias": model_spec,
        "backend": "openai",
        "model": model_spec,
        "family": fam,
        "tier": "premium" if fam in PREMIUM_FAMILIES else "standard",
    }


def resolve_model_spec(model_alias: str) -> tuple[str, str, str]:
    """Return (backend, model_id, family) from alias or prefixed spec."""
    entry = resolve_model_entry(model_alias)
    return entry["backend"], entry["model"], entry["family"]


def is_premium_model(model_alias: str) -> bool:
    entry = resolve_model_entry(model_alias)
    if entry.get("tier") == "standard":
        return False
    if entry.get("tier") == "premium":
        return True
    return entry["family"] in PREMIUM_FAMILIES


def estimate_quota_usage(models: list[str], *, calls_per_model: int) -> dict[str, Any]:
    """Estimate premium vs standard LLM calls before launching a run."""
    prem_models = [m for m in models if is_premium_model(m)]
    std_models = [m for m in models if not is_premium_model(m)]
    prem_calls = len(prem_models) * max(0, calls_per_model)
    std_calls = len(std_models) * max(0, calls_per_model)
    return {
        "premium_models": prem_models,
        "standard_models": std_models,
        "premium_calls": prem_calls,
        "standard_calls": std_calls,
        "total_calls": prem_calls + std_calls,
    }


def enforce_premium_quota(
    models: list[str],
    *,
    calls_per_model: int,
    max_premium_calls: int = 0,
    context: str = "",
) -> dict[str, Any]:
    """Hard circuit-breaker to prevent accidental quota burn on premium frontier judges."""
    report = estimate_quota_usage(models, calls_per_model=calls_per_model)
    report["max_premium_calls"] = max_premium_calls
    if max_premium_calls > 0 and report["premium_calls"] > max_premium_calls:
        raise ValueError(
            f"Premium quota guard triggered ({context or 'run'}): estimated {report['premium_calls']} premium calls "
            f"for {report['premium_models']} exceeds --max-premium-calls={max_premium_calls}. "
            "Use a smaller holdout sample, compact blind packet export, or raise --max-premium-calls explicitly."
        )
    return report


def extract_json_object(text: str) -> dict[str, Any] | None:
    s = (text or "").strip()
    if not s:
        return None
    fenced = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", s, flags=re.S)
    for cand in reversed(fenced):
        try:
            obj = json.loads(cand)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass
    start = s.find("{")
    end = s.rfind("}")
    if start >= 0 and end > start:
        try:
            obj = json.loads(s[start : end + 1])
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass
    return None


def _call_openai_compatible_text(
    entry: dict[str, Any],
    prompt: str,
    *,
    system_prompt: str = "",
    expect_json: bool = False,
    timeout: int = 120,
    retries: int = 2,
) -> str:
    base_url = str(entry.get("base_url") or os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
    api_key_env = str(entry.get("api_key_env") or "OPENAI_API_KEY")
    api_key = str(entry.get("api_key") or os.environ.get(api_key_env) or "").strip()
    if not api_key and not any(h in base_url for h in ("localhost", "127.0.0.1", "0.0.0.0")):
        return f"ERROR: Missing API key in environment variable `{api_key_env}` for model `{entry['alias']}`."

    endpoint = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
    messages: list[dict[str, str]] = []
    if system_prompt.strip():
        messages.append({"role": "system", "content": system_prompt.strip()})
    messages.append({"role": "user", "content": prompt})

    payload: dict[str, Any] = {
        "model": entry["model"],
        "messages": messages,
    }
    if "temperature" in entry:
        payload["temperature"] = entry["temperature"]
    if expect_json and entry.get("use_response_format_json"):
        payload["response_format"] = {"type": "json_object"}
    if isinstance(entry.get("extra_body"), dict):
        payload.update(entry["extra_body"])

    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if isinstance(entry.get("headers"), dict):
        for k, v in entry["headers"].items():
            headers[str(k)] = str(v)

    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    last_raw = ""
    for attempt in range(max(1, retries)):
        try:
            req = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw_resp = resp.read().decode("utf-8", errors="replace")
            data = json.loads(raw_resp)
            choices = data.get("choices") or []
            if choices:
                msg = choices[0].get("message") or {}
                content = msg.get("content")
                if isinstance(content, str):
                    return content.strip()
                if isinstance(content, list):
                    parts = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
                    return "\n".join(parts).strip()
            last_raw = f"ERROR: Empty choices from OpenAI-compatible endpoint: {raw_resp[:240]}"
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")[:300]
            last_raw = f"ERROR: HTTP {exc.code} from {endpoint}: {err_body}"
            if exc.code in (400, 401, 403, 404):
                return last_raw
        except Exception as exc:
            last_raw = f"ERROR: {exc}"
        if attempt + 1 < retries:
            time.sleep(2)
    return last_raw


def _call_anthropic_text(
    entry: dict[str, Any],
    prompt: str,
    *,
    system_prompt: str = "",
    timeout: int = 120,
    retries: int = 2,
) -> str:
    base_url = str(entry.get("base_url") or os.environ.get("ANTHROPIC_BASE_URL") or "https://api.anthropic.com").rstrip("/")
    api_key_env = str(entry.get("api_key_env") or "ANTHROPIC_API_KEY")
    api_key = str(entry.get("api_key") or os.environ.get(api_key_env) or "").strip()
    if not api_key:
        return f"ERROR: Missing API key in environment variable `{api_key_env}` for model `{entry['alias']}`."

    endpoint = base_url if base_url.endswith("/v1/messages") else f"{base_url}/v1/messages"
    payload: dict[str, Any] = {
        "model": entry["model"],
        "max_tokens": int(entry.get("max_tokens") or 4096),
        "messages": [{"role": "user", "content": prompt}],
    }
    if system_prompt.strip():
        payload["system"] = system_prompt.strip()
    if "temperature" in entry:
        payload["temperature"] = entry["temperature"]

    headers = {
        "Content-Type": "application/json",
        "x-api-key": api_key,
        "anthropic-version": str(entry.get("anthropic_version") or "2023-06-01"),
    }
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    last_raw = ""
    for attempt in range(max(1, retries)):
        try:
            req = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw_resp = resp.read().decode("utf-8", errors="replace")
            data = json.loads(raw_resp)
            blocks = data.get("content") or []
            parts = [b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text"]
            if parts:
                return "\n".join(parts).strip()
            last_raw = f"ERROR: Empty content from Anthropic endpoint: {raw_resp[:240]}"
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")[:300]
            last_raw = f"ERROR: HTTP {exc.code} from {endpoint}: {err_body}"
            if exc.code in (400, 401, 403, 404):
                return last_raw
        except Exception as exc:
            last_raw = f"ERROR: {exc}"
        if attempt + 1 < retries:
            time.sleep(2)
    return last_raw


def resolve_codex_bin() -> str:
    env_bin = os.environ.get("TRUEGAUGE_CODEX_BIN", "").strip()
    if env_bin and Path(env_bin).exists():
        return env_bin
    in_path = shutil.which("codex")
    if in_path:
        return in_path
    raise FileNotFoundError(
        "Codex CLI binary not found in PATH. Install `codex` CLI or set TRUEGAUGE_CODEX_BIN=/path/to/codex."
    )


def _call_codex_text(model_id: str, prompt: str, *, timeout: int = 180, retries: int = 2) -> str:
    codex_bin = resolve_codex_bin()
    base_model, effort = (model_id.split("@", 1) + ["medium"])[:2]
    base_model = base_model.strip() or "o3"
    effort = effort.strip() or "medium"
    last_raw = ""
    with tempfile.TemporaryDirectory(prefix="truegauge_codex_") as td:
        out_file = Path(td) / "last_msg.txt"
        for attempt in range(max(1, retries)):
            try:
                proc = subprocess.run(
                    [
                        codex_bin,
                        "exec",
                        "-m",
                        base_model,
                        "-c",
                        'web_search="disabled"',
                        "-c",
                        f'model_reasoning_effort="{effort}"',
                        "--sandbox",
                        "read-only",
                        "--ephemeral",
                        "--skip-git-repo-check",
                        "--output-last-message",
                        str(out_file),
                        "-",
                    ],
                    input=prompt,
                    cwd=td,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=timeout,
                )
                last_raw = out_file.read_text(encoding="utf-8").strip() if out_file.is_file() else proc.stdout.strip()
                if last_raw:
                    return last_raw
            except Exception as exc:
                last_raw = f"ERROR: {exc}"
            if attempt + 1 < retries:
                time.sleep(2)
    return last_raw


def _call_external_cli_text(cmd: list[str], prompt: str, *, timeout: int = 180, retries: int = 2) -> str:
    last_raw = ""
    with tempfile.TemporaryDirectory(prefix="truegauge_cli_") as td:
        for attempt in range(max(1, retries)):
            try:
                proc = subprocess.run(
                    cmd,
                    input=prompt,
                    cwd=td,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=timeout,
                )
                last_raw = (proc.stdout or proc.stderr or "").strip()
                if proc.returncode == 0 and last_raw:
                    return last_raw
                if is_policy_refusal(last_raw):
                    return last_raw
            except Exception as exc:
                last_raw = f"ERROR: {exc}"
            if attempt + 1 < retries:
                time.sleep(2)
    return last_raw


def call_model_text(
    model_alias: str,
    prompt: str,
    *,
    system_prompt: str = "",
    expect_json: bool = False,
    timeout: int = 120,
    retries: int = 2,
) -> str:
    """Invoke any configured backend (OpenAI-compatible API, Anthropic API, or local CLI) and return raw text."""
    entry = resolve_model_entry(model_alias)
    backend = entry["backend"]
    model_id = entry["model"]
    merged_prompt = f"{system_prompt.strip()}\n\n{prompt}" if system_prompt.strip() and backend not in ("openai", "anthropic") else prompt

    if backend == "openai":
        return _call_openai_compatible_text(
            entry, prompt, system_prompt=system_prompt, expect_json=expect_json, timeout=timeout, retries=retries
        )
    if backend == "anthropic":
        return _call_anthropic_text(entry, prompt, system_prompt=system_prompt, timeout=timeout, retries=retries)
    if backend == "codex":
        return _call_codex_text(model_id, merged_prompt, timeout=max(timeout, 180), retries=retries)
    if backend == "claude":
        bin_p = shutil.which("claude")
        if not bin_p:
            return "ERROR: `claude` CLI not found in PATH."
        return _call_external_cli_text([bin_p, "-p", "--model", model_id], merged_prompt, timeout=max(timeout, 180), retries=retries)
    if backend == "gemini":
        bin_p = shutil.which("gemini")
        if not bin_p:
            return "ERROR: `gemini` CLI not found in PATH."
        return _call_external_cli_text([bin_p, "-m", model_id, "-p", ""], merged_prompt, timeout=max(timeout, 180), retries=retries)
    if backend == "cli":
        cmd = [str(part).replace("{model}", model_id) for part in (entry.get("command") or [])]
        if not cmd:
            return f"ERROR: Custom CLI alias `{model_alias}` is missing `command` in models.json."
        return _call_external_cli_text(cmd, merged_prompt, timeout=max(timeout, 180), retries=retries)
    return f"ERROR: Unsupported backend `{backend}` for model `{model_alias}`."


def call_model_json(
    model_alias: str,
    prompt: str,
    *,
    system_prompt: str = "",
    timeout: int = 120,
    retries: int = 2,
) -> tuple[dict[str, Any] | None, str]:
    """Call configured model and parse a JSON object from its response."""
    last_raw = ""
    for attempt in range(max(1, retries)):
        last_raw = call_model_text(
            model_alias,
            prompt,
            system_prompt=system_prompt,
            expect_json=True,
            timeout=timeout,
            retries=1,
        )
        obj = extract_json_object(last_raw)
        if obj is not None:
            return obj, last_raw
        if is_policy_refusal(last_raw) or is_provider_error(last_raw):
            return None, last_raw
        if attempt + 1 < retries:
            time.sleep(2)
    return None, last_raw


def run_batch_reviews(
    tasks: list[dict[str, Any]],
    *,
    model_alias: str,
    workers: int = 4,
    timeout: int = 120,
) -> list[dict[str, Any]]:
    """Run blind JSON reviews concurrently across tasks: [{case_id, prompt, meta}]."""
    results: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        fut_map = {
            ex.submit(call_model_json, model_alias, t["prompt"], timeout=timeout): t
            for t in tasks
        }
        for fut in as_completed(fut_map):
            task = fut_map[fut]
            obj, raw = fut.result()
            results.append({"case_id": task["case_id"], "meta": task.get("meta") or {}, "parsed": obj, "raw": raw})
    results.sort(key=lambda x: x["case_id"])
    return results
