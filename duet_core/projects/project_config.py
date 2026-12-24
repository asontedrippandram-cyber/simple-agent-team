"""项目配置（.duet/config.json）与提示词副本的读写；环境变量里的密钥对外打码。"""

from __future__ import annotations

import json
import re
from pathlib import Path

from ..adapters import ADAPTERS
from ..common import ROLES, TOOL_DIR, DuetError
from ..gitops import exclude_from_git
from ..state import load_config
from .envdetect import PERMISSION_PRESETS
from .store import CHECK_NAME_RE, StoreError, _atomic_write_json, record_recent_model

PROMPT_NAMES = (
    "implementer.md",
    "verifier.md",
    "to_implementer.md",
    "to_verifier.md",
    "stage_implementer.md",
    "stage_verifier.md",
)

# ──────────────────────── 配置 & 提示词 ────────────────────────

# 环境变量：变量名含这些字样，或值形似密钥/含 URL 凭据时，接口只返回占位符而不是明文
SECRET_KEY_RE = re.compile(r"KEY|TOKEN|SECRET|PASSW|PWD|CREDENTIAL|AUTH|PRIVATE|SIGNING", re.I)

SECRET_PREFIX_RE = re.compile(r"^(?:sk-|ghp_|gho_|github_pat_|xox[baprs]-|AKIA|AIza|eyJ[A-Za-z0-9_-]+\.)[\w.\-]*")

SECRET_VALUE_RE = re.compile(r"^(?:sk-|ghp_|gho_|github_pat_|xox[baprs]-|AKIA|AIza)[\w\-]*|^[A-Za-z0-9_\-+=]{40,}$")

_URL_CREDS_RE = re.compile(r"://[^/\s:@]+:[^/\s@]+@")

_PATH_LIKE_RE = re.compile(r"^(?:/|~[/\\]|\.{1,2}[/\\]|[A-Za-z]:[/\\]|https?://)")

ENV_MASK = "__DUET_SECRET__"

ENV_MASKS = (ENV_MASK, "••••••••")


def is_secret_env(key: str, value) -> bool:
    if SECRET_KEY_RE.search(str(key)):
        return True
    val = str(value or "").strip()
    if not val:
        return False
    if SECRET_PREFIX_RE.search(val) or _URL_CREDS_RE.search(val):
        return True
    if _PATH_LIKE_RE.search(val) or val.count("/") >= 2 or val.count("\\") >= 2:
        return False
    return bool(SECRET_VALUE_RE.search(val))


def mask_env(env) -> dict:
    return {str(k): (ENV_MASK if is_secret_env(k, v) else str(v)) for k, v in (env or {}).items()}


def merge_env(stored, incoming) -> dict:
    """把接口收到的环境变量与已保存的合并：占位符表示"保留原值"。"""
    stored = stored if isinstance(stored, dict) else {}
    out = {}
    for k, v in (incoming or {}).items():
        if str(v).strip() in ENV_MASKS:
            if k not in stored:
                raise StoreError(400, f"环境变量 {k} 的占位符没有对应的已保存值，请填写实际内容")
            out[str(k)] = str(stored[k])
        else:
            out[str(k)] = str(v)
    return out


def _infer_preset(cli: str, args) -> str:
    if args is None:
        return "standard"
    full = PERMISSION_PRESETS.get(cli, {}).get("full")
    if full is not None and list(args) == full:
        return "full"
    return "custom"


def read_config(workdir: Path) -> dict:
    dd = workdir / ".duet"
    try:
        cfg = load_config(dd)
    except DuetError as e:
        raise StoreError(400, str(e)) from e
    checks = cfg.get("checks") if isinstance(cfg.get("checks"), list) else []
    for r in ROLES:
        cfg[r]["effort"] = str(cfg[r].get("effort") or "").strip()
        cfg[r]["permission_preset"] = _infer_preset(cfg[r]["cli"], cfg[r].get("args"))
        cfg[r]["env"] = mask_env(cfg[r].get("env"))
    cfg["checks"] = checks
    return cfg


def write_config(workdir: Path, body: dict) -> dict:
    dd = workdir / ".duet"
    try:
        cur = load_config(dd)
    except DuetError as e:
        raise StoreError(400, str(e)) from e
    out_cfg = json.loads(json.dumps(cur))
    for r in ROLES:
        if r in body:
            spec = body[r]
            if not isinstance(spec, dict):
                raise StoreError(400, f"{r} 配置必须为对象")
            cli = str(spec.get("cli") or cur[r]["cli"])
            if cli not in ADAPTERS:
                raise StoreError(400, f"不支持的 CLI：{cli}")
            cli_changed = cli != cur[r]["cli"]
            model = str(spec.get("model") or "").strip()
            if "effort" in spec:
                effort = str(spec.get("effort") or "").strip()
            else:
                effort = "" if cli_changed else str(cur[r].get("effort") or "").strip()
            if effort and not re.match(r"^[A-Za-z0-9_-]{1,32}$", effort):
                raise StoreError(400, f"{r}.effort 格式非法：{effort}")
            preset = spec.get("permission_preset")
            if preset in ("standard", "full"):
                args = PERMISSION_PRESETS[cli][preset]
            elif "args" in spec:
                a = spec["args"]
                if a is not None and (not isinstance(a, list) or not all(isinstance(x, str) for x in a)):
                    raise StoreError(400, f"{r}.args 必须为 null 或字符串数组")
                args = a
            else:
                args = None if cli_changed else cur[r].get("args")
            new_role = {"cli": cli, "model": model, "effort": effort, "args": args}
            bin_val = spec.get("bin") if "bin" in spec else (None if cli_changed else cur[r].get("bin"))
            if bin_val:
                new_role["bin"] = str(bin_val).strip()
            env_val = spec.get("env") if "env" in spec else (None if cli_changed else cur[r].get("env"))
            if env_val is not None:
                if not isinstance(env_val, dict):
                    raise StoreError(400, f"{r}.env 必须为键值对对象")
                try:
                    merged_env = merge_env(cur[r].get("env"), env_val)
                except StoreError as e:
                    raise StoreError(400, f"{r}.env：{e.message}") from e
                clean_env = {}
                for ek, ev in merged_env.items():
                    k_str = str(ek).strip()
                    if not k_str or "=" in k_str or any(c.isspace() for c in k_str):
                        raise StoreError(400, f"{r}.env 包含非法变量名：{ek}")
                    clean_env[k_str] = str(ev)
                if clean_env:
                    new_role["env"] = clean_env
            out_cfg[r] = new_role
            if model:
                record_recent_model(cli, model)
    for k, lo, hi, label in (
        ("max_rounds", 1, 99, "轮次上限"),
        ("turn_timeout_sec", 10, 86400, "单轮超时（秒）"),
        ("inline_limit", 500, 200000, "内联上限"),
        ("cli_retries", 0, 5, "CLI 自动重试次数"),
        ("retry_delay_sec", 0, 300, "重试间隔（秒）"),
    ):
        if k in body:
            val = body[k]
            if k == "retry_delay_sec":
                if isinstance(val, bool) or not isinstance(val, (int, float)) or not (lo <= val <= hi):
                    raise StoreError(400, f"{label} 必须为 {lo}~{hi} 的数字")
            elif isinstance(val, bool) or not isinstance(val, int) or not (lo <= val <= hi):
                raise StoreError(400, f"{label} 必须为 {lo}~{hi} 的整数")
            out_cfg[k] = val
    if "tests_dir" in body:
        td = str(body["tests_dir"] or "").strip()
        parts = Path(td).parts if td else ()
        if (
            not td
            or td.startswith(("/", "\\"))
            or not parts
            or any(p in (".", "..") or p.startswith(".") for p in parts)
        ):
            raise StoreError(400, "tests_dir 必须为项目内非隐藏子目录的相对路径")
        out_cfg["tests_dir"] = Path(*parts).as_posix()
    if "checks" in body:
        cks = body["checks"]
        if not isinstance(cks, list):
            raise StoreError(400, "checks 必须为数组")
        seen = set()
        clean_cks = []
        for item in cks:
            if not isinstance(item, dict):
                raise StoreError(400, "检查命令项必须为对象")
            cname = str(item.get("name") or "").strip()
            cmd = str(item.get("command") or "").strip()
            ccwd = str(item.get("cwd") or ".").strip() or "."
            if not cname or not CHECK_NAME_RE.match(cname) or cname in seen:
                raise StoreError(400, f"检查命令名称非法或重复：{cname}")
            if not cmd:
                raise StoreError(400, f"检查命令「{cname}」不能为空")
            seen.add(cname)
            clean_cks.append({"name": cname, "command": cmd, "cwd": ccwd})
        out_cfg["checks"] = clean_cks
    dd.mkdir(parents=True, exist_ok=True)
    _atomic_write_json(dd / "config.json", out_cfg)
    exclude_from_git(workdir)
    return read_config(workdir)


def list_prompts(workdir: Path) -> list[dict]:
    dd = workdir / ".duet"
    res = []
    for name in PROMPT_NAMES:
        custom_p = dd / "prompts" / name
        default_p = TOOL_DIR / "prompts" / name
        default_txt = default_p.read_text(encoding="utf-8") if default_p.exists() else ""
        is_custom = custom_p.is_file()
        txt = custom_p.read_text(encoding="utf-8") if is_custom else default_txt
        res.append({"name": name, "custom": is_custom, "text": txt, "default_text": default_txt})
    return res


def read_prompt(workdir: Path, name: str) -> dict:
    if name not in PROMPT_NAMES:
        raise StoreError(400, f"不支持的提示词文件：{name}")
    return next(x for x in list_prompts(workdir) if x["name"] == name)


def write_prompt(workdir: Path, name: str, text: str) -> dict:
    if name not in PROMPT_NAMES:
        raise StoreError(400, f"不支持的提示词文件：{name}")
    p = workdir / ".duet" / "prompts" / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return read_prompt(workdir, name)


def reset_prompt(workdir: Path, name: str) -> dict:
    if name not in PROMPT_NAMES:
        raise StoreError(400, f"不支持的提示词文件：{name}")
    p = workdir / ".duet" / "prompts" / name
    if p.exists():
        p.unlink()
    return read_prompt(workdir, name)
