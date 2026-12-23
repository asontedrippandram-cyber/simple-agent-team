"""环境探测：本机已安装的 CLI、各 CLI 配置文件里的模型，以及任务开始前的预检。"""

from __future__ import annotations

import concurrent.futures
import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

from ..adapters import ADAPTERS, CLI_DEFAULT_ARGS
from ..common import CN, ROLES
from .store import is_git_repo, load_settings

PERMISSION_PRESETS = {
    "claude": {"standard": None, "full": ["--dangerously-skip-permissions"]},
    "codex": {"standard": None, "full": ["--dangerously-bypass-approvals-and-sandbox"]},
    "agy": {"standard": None, "full": ["--dangerously-skip-permissions"]},
    "opencode": {"standard": None, "full": ["--auto"]},
    "gemini": {"standard": None, "full": ["--yolo"]},
}

# 各 CLI 权限档位的真实参数与风险元信息：agy / opencode / gemini 无头模式默认即为全放开权限
PRESET_INFO = {
    cli: {
        "standard_args": list(CLI_DEFAULT_ARGS.get(cli, [])),
        "full_args": list(PERMISSION_PRESETS[cli]["full"]),
        "standard_is_full": list(CLI_DEFAULT_ARGS.get(cli, [])) == list(PERMISSION_PRESETS[cli]["full"]),
    }
    for cli in PERMISSION_PRESETS
}

KNOWN_CLI_ORDER = tuple(ADAPTERS.keys())

OTHER_CODING_CLIS = ("aider", "qwen", "goose", "cline", "amp", "droid", "kimi")

_env_lock = threading.Lock()

_env_cache: dict[tuple, tuple[float, dict]] = {}

ENV_CACHE_TTL_SEC = 60.0

ENV_CACHE_MAX_ENTRIES = 16

# ──────────────────────── 环境检测 & 动态模型发现 ────────────────────────


def _add_model(items: list[dict], seen: set[str], mid: str, label: str = "", detail: str = "", source: str = "") -> None:
    s = str(mid or "").strip()
    if not s or s in seen:
        return
    seen.add(s)
    items.append({"id": s, "label": label or s, "detail": detail, "source": source})


def _read_json_safe(p: Path) -> dict | None:
    if not p.is_file():
        return None
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def discover_models_claude(workdir: Path | None = None) -> tuple[str, list[dict]]:
    home = Path.home()
    files = [home / ".claude" / "settings.json", home / ".claude" / "settings.local.json"]
    if workdir:
        files += [workdir / ".claude" / "settings.json", workdir / ".claude" / "settings.local.json"]
    default_model = ""
    items: list[dict] = []
    seen: set[str] = set()
    for f in files:
        d = _read_json_safe(f)
        if not d:
            continue
        if isinstance(d.get("model"), str) and d["model"].strip():
            default_model = d["model"].strip()
        picker = d.get("modelPicker")
        if isinstance(picker, dict) and isinstance(picker.get("options"), list):
            for opt in picker["options"]:
                if isinstance(opt, dict) and opt.get("model"):
                    _add_model(
                        items,
                        seen,
                        opt["model"],
                        str(opt.get("label") or opt["model"]),
                        str(opt.get("description") or ""),
                        "claude-picker",
                    )
        if default_model:
            _add_model(items, seen, default_model, default_model, "默认配置", "claude-settings")
        ms = d.get("modelSettings")
        if isinstance(ms, dict):
            for k in ms.keys():
                _add_model(items, seen, str(k), str(k), "", "claude-modelSettings")
        env = d.get("env")
        if isinstance(env, dict):
            caps = env.get("CLAUDE_CODE_MODEL_CAPABILITIES")
            if isinstance(caps, str):
                for part in caps.split(";"):
                    mid = part.split("=", 1)[0].strip()
                    if mid:
                        _add_model(items, seen, mid, mid, "capabilities", "claude-env")
            for ek in (
                "ANTHROPIC_MODEL",
                "ANTHROPIC_DEFAULT_SONNET_MODEL",
                "ANTHROPIC_DEFAULT_OPUS_MODEL",
                "ANTHROPIC_DEFAULT_HAIKU_MODEL",
                "ANTHROPIC_SMALL_FAST_MODEL",
            ):
                if isinstance(env.get(ek), str) and env[ek].strip():
                    _add_model(items, seen, env[ek].strip(), env[ek].strip(), ek, "claude-env")
    for ek in ("ANTHROPIC_MODEL", "CLAUDE_MODEL"):
        v = (os.environ.get(ek) or "").strip()
        if v:
            _add_model(items, seen, v, v, ek, "env")
    return default_model, items


def discover_models_codex(workdir: Path | None = None) -> tuple[str, list[dict]]:
    home = Path.home()
    default_model = ""
    items: list[dict] = []
    seen: set[str] = set()
    tomls = [home / ".codex" / "config.toml"]
    if workdir:
        tomls.append(workdir / ".codex" / "config.toml")
    for tf in tomls:
        if not tf.is_file():
            continue
        section = ""
        try:
            for raw in tf.read_text(encoding="utf-8", errors="replace").splitlines():
                ln = raw.split("#", 1)[0].strip()
                if not ln:
                    continue
                if ln.startswith("[") and ln.endswith("]"):
                    section = ln[1:-1].strip()
                    continue
                m = re.match(r'^model\s*=\s*"([^"]+)"', ln)
                if m:
                    mid = m.group(1).strip()
                    if not section:
                        default_model = mid
                        _add_model(items, seen, mid, mid, "默认配置", "codex-config")
                    elif section.startswith("profiles."):
                        _add_model(items, seen, mid, mid, section, "codex-profile")
        except OSError:
            pass
    cache = _read_json_safe(home / ".codex" / "models_cache.json")
    if cache and isinstance(cache.get("models"), list):
        for m in cache["models"]:
            if not isinstance(m, dict):
                continue
            slug = str(m.get("slug") or m.get("id") or "").strip()
            if not slug:
                continue
            if m.get("visibility") == "hide" and slug != default_model:
                continue
            disp = str(m.get("display_name") or slug).strip()
            _add_model(items, seen, slug, disp, str(m.get("description") or "")[:60], "codex-cache")
    return default_model, items


def discover_models_agy(resolved_bin: str = "") -> tuple[str, list[dict]]:
    home = Path.home()
    default_model = ""
    items: list[dict] = []
    seen: set[str] = set()
    st = _read_json_safe(home / ".gemini" / "antigravity-cli" / "settings.json")
    if st and isinstance(st.get("model"), str) and st["model"].strip():
        default_model = st["model"].strip()
    if resolved_bin and not os.path.basename(resolved_bin).startswith("fake-"):
        try:
            r = subprocess.run([resolved_bin, "models"], capture_output=True, text=True, timeout=8)
            for raw in (r.stdout or "").splitlines():
                if "\t" in raw:
                    mid, disp = raw.split("\t", 1)
                    _add_model(items, seen, mid.strip(), disp.strip(), "", "agy-cli")
        except (OSError, subprocess.SubprocessError):
            pass
    if default_model:
        matched = next((m for m in items if m["id"] == default_model or m["label"] == default_model), None)
        if matched:
            if not matched["detail"]:
                matched["detail"] = "默认配置"
        else:
            _add_model(items, seen, default_model, default_model, "默认配置", "agy-settings")
    return default_model, items


def discover_models_opencode(resolved_bin: str = "") -> tuple[str, list[dict]]:
    home = Path.home()
    default_model = ""
    items: list[dict] = []
    seen: set[str] = set()
    cfg = _read_json_safe(home / ".config" / "opencode" / "opencode.json")
    if cfg:
        if isinstance(cfg.get("model"), str) and cfg["model"].strip():
            default_model = cfg["model"].strip()
            _add_model(items, seen, default_model, default_model, "默认配置", "opencode-config")
        provs = cfg.get("provider")
        if isinstance(provs, dict):
            for pname, pcfg in provs.items():
                if not isinstance(pcfg, dict):
                    continue
                pmodels = pcfg.get("models")
                if isinstance(pmodels, dict):
                    for mk, mv in pmodels.items():
                        full_id = f"{pname}/{mk}"
                        lbl = str(mv.get("name") or full_id) if isinstance(mv, dict) else full_id
                        _add_model(items, seen, full_id, lbl, f"provider:{pname}", "opencode-config")
    if resolved_bin and not os.path.basename(resolved_bin).startswith("fake-"):
        try:
            r = subprocess.run([resolved_bin, "models"], capture_output=True, text=True, timeout=8)
            for raw in (r.stdout or "").splitlines():
                ln = raw.strip()
                if ln and "/" in ln and " " not in ln and not ln.startswith(("#", "[", "Fetching")):
                    _add_model(items, seen, ln, ln, "", "opencode-cli")
        except (OSError, subprocess.SubprocessError):
            pass
    return default_model, items


def discover_models_gemini() -> tuple[str, list[dict]]:
    home = Path.home()
    default_model = ""
    items: list[dict] = []
    seen: set[str] = set()
    st = _read_json_safe(home / ".gemini" / "settings.json")
    if st and isinstance(st.get("model"), str) and st["model"].strip():
        default_model = st["model"].strip()
        _add_model(items, seen, default_model, default_model, "默认配置", "gemini-settings")
    return default_model, items


def discover_agent_models(cli: str, resolved_bin: str = "", workdir: Path | None = None) -> tuple[str, list[dict]]:
    if cli == "claude":
        return discover_models_claude(workdir)
    if cli == "codex":
        return discover_models_codex(workdir)
    if cli == "agy":
        return discover_models_agy(resolved_bin)
    if cli == "opencode":
        return discover_models_opencode(resolved_bin)
    if cli == "gemini":
        return discover_models_gemini()
    return "", []


def _probe_binary(bin_name: str) -> dict:
    resolved = None
    if os.path.sep in bin_name:
        p = Path(bin_name).expanduser()
        if p.is_file() and os.access(p, os.X_OK):
            resolved = os.path.abspath(str(p))
    else:
        resolved = shutil.which(bin_name)
    if not resolved:
        return {"found": False, "path": "", "version": "", "error": f"未找到可执行文件：{bin_name}"}
    try:
        r = subprocess.run([resolved, "--version"], capture_output=True, text=True, timeout=5)
        out = (r.stdout or r.stderr or "").strip().splitlines()
        ver = out[0][:120] if out else ""
        if r.returncode != 0 and not ver:
            return {"found": True, "path": resolved, "version": "", "error": f"--version 退出码 {r.returncode}"}
        return {"found": True, "path": resolved, "version": ver, "error": None}
    except subprocess.TimeoutExpired:
        return {"found": True, "path": resolved, "version": "", "error": "--version 超时（>5s）"}
    except OSError as e:
        return {"found": False, "path": resolved, "version": "", "error": str(e)}


def _overlay_user_models(res: dict) -> dict:
    out = json.loads(json.dumps(res))
    settings = load_settings()
    mo = settings.get("model_options") or {}
    rm = settings.get("recent_models") or {}
    for cli in KNOWN_CLI_ORDER:
        if cli not in out or not isinstance(out[cli], dict):
            continue
        models = out[cli].setdefault("models", [])
        seen = {m["id"] for m in models if isinstance(m, dict) and m.get("id")}
        for src, arr in (("user", mo.get(cli) or []), ("recent", rm.get(cli) or [])):
            for m in arr:
                _add_model(models, seen, m, m, "用户追加" if src == "user" else "最近使用", src)
    return out


def detect_env(cfg: dict | None = None, force: bool = False, workdir: Path | None = None) -> dict:
    """探测各 CLI 与模型。结果按（项目目录, 自定义 bin）缓存 60 秒；force=True 强制重新探测。"""
    custom_bins: dict[str, str] = {}
    if cfg:
        for r in ROLES:
            cli = cfg[r]["cli"]
            b = cfg[r].get("bin")
            if b:
                custom_bins[cli] = b
    cacheable = not force
    key = (str(workdir.resolve()) if workdir else "", tuple(sorted(custom_bins.items())))
    if cacheable:
        with _env_lock:
            hit = _env_cache.get(key)
            if hit and (time.time() - hit[0]) < ENV_CACHE_TTL_SEC:
                return _overlay_user_models(hit[1])

    def probe_one(cli: str) -> tuple[str, dict]:
        b = custom_bins.get(cli, cli)
        info = _probe_binary(b)
        info["id"] = cli
        if info["found"]:
            default_m, models = discover_agent_models(cli, info["path"], workdir=workdir)
            info["default_model"] = default_m
            info["models"] = models
        else:
            info["default_model"] = ""
            info["models"] = []
        return cli, info

    res: dict = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(KNOWN_CLI_ORDER)) as ex:
        for cli, info in ex.map(probe_one, KNOWN_CLI_ORDER):
            res[cli] = info

    res["_agents"] = [cli for cli in KNOWN_CLI_ORDER if res[cli]["found"]]
    res["_all_adapters"] = list(KNOWN_CLI_ORDER)
    res["_presets"] = PRESET_INFO
    res["_other_detected"] = [{"id": c, "path": shutil.which(c)} for c in OTHER_CODING_CLIS if shutil.which(c)]
    with _env_lock:  # 强制探测的结果同样写回缓存
        if len(_env_cache) >= ENV_CACHE_MAX_ENTRIES:
            oldest = min(_env_cache, key=lambda k: _env_cache[k][0])
            _env_cache.pop(oldest, None)
        _env_cache[key] = (time.time(), json.loads(json.dumps(res)))
    return _overlay_user_models(res)


def run_preflight(workdir: Path, cfg: dict, ping: bool = False) -> dict:
    env_info = detect_env(cfg=cfg, force=True, workdir=workdir)
    checks: list[dict] = []
    git_ok = is_git_repo(workdir)
    checks.append(
        {
            "id": "git",
            "label": "Git 仓库",
            "level": "ok" if git_ok else "warn",
            "detail": "已是 git 仓库" if git_ok else "非 git 目录（无法追踪改动，建议初始化 git）",
        }
    )
    if git_ok:
        r = subprocess.run(["git", "status", "--porcelain"], cwd=workdir, capture_output=True, text=True, timeout=5)
        dirty = [ln for ln in r.stdout.splitlines() if ln.strip() and not ln[3:].startswith(".duet")]
        checks.append(
            {
                "id": "git_clean",
                "label": "工作区状态",
                "level": "ok" if not dirty else "warn",
                "detail": "工作区干净" if not dirty else f"有 {len(dirty)} 项未提交改动",
                "dirty_count": len(dirty),
            }
        )
    for role in ROLES:
        cli = cfg[role]["cli"]
        b = cfg[role].get("bin") or cli
        info = env_info.get(cli)
        if cfg[role].get("bin"):
            expected = os.path.abspath(str(Path(b).expanduser())) if os.path.sep in b else (shutil.which(b) or "")
            if not info or info.get("path") != expected:
                info = _probe_binary(b)
        if not info:
            info = _probe_binary(b)
        ok = info["found"] and not info["error"]
        checks.append(
            {
                "id": f"cli_{role}",
                "label": f"{CN[role]} CLI（{cli}）",
                "level": "ok" if ok else "error",
                "detail": info["version"] or info["path"] if ok else (info["error"] or f"找不到 {b}"),
            }
        )
    tdir = workdir / cfg["tests_dir"]
    t_exists = tdir.exists() and any(tdir.iterdir()) if tdir.is_dir() else tdir.exists()
    checks.append(
        {
            "id": "tests_dir",
            "label": f"测试目录（{cfg['tests_dir']}/）",
            "level": "warn" if t_exists else "ok",
            "detail": "已存在文件，验证者会在其中追加测试" if t_exists else "尚未创建（将由验证者自动生成）",
        }
    )
    if ping:
        dd = workdir / ".duet"
        (dd / "raw").mkdir(parents=True, exist_ok=True)
        for role in ROLES:
            cli = cfg[role]["cli"]
            try:
                ag = ADAPTERS[cli](role, cfg[role], workdir, dd, 25)
                res = ag.run("请仅回复 OK", None)
                ok = not res.get("error") and bool((res.get("text") or "").strip())
                checks.append(
                    {
                        "id": f"ping_{role}",
                        "label": f"{CN[role]} 连通性",
                        "level": "ok" if ok else "error",
                        "detail": "响应正常" if ok else (res.get("error") or "空回复"),
                    }
                )
            except Exception as e:  # noqa: BLE001
                checks.append({"id": f"ping_{role}", "label": f"{CN[role]} 连通性", "level": "error", "detail": str(e)})
    return {"ok": all(c["level"] != "error" for c in checks), "checks": checks, "env": env_info}
