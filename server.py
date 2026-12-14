#!/usr/bin/env python
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 qyidc
# -*- coding: utf-8 -*-
"""
Loom Console 管理器
===================
桌面壳(WebView2) → 本管理器 HTTP(8788) → loom-serve(OpenAI 兼容, 18080)

职责:
  * 模型包扫描（HF 缓存里的 loom 包 / 任意含 model.json 的目录）
  * loom-serve 生命周期: 启动 / 停止 / 崩溃检测 / 日志
  * /v1/chat/completions SSE 流式代理
  * 算子工作台: .loom 文件读写、loom-compile / loom-check / loom-run 调用
  * 指标（collect_metrics.ps1 → GPU/CPU/RAM）

用法:  python server.py  [--no-browser]
"""
import json
import os
import re
import subprocess
import sys
import shutil
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, urlparse


def _read_app_version():
    """版本号：优先读安装目录的 VERSION 文件（安装包写入），否则用内置值。"""
    for cand in (Path(__file__).resolve().parent.parent / "VERSION",
                 Path(__file__).resolve().parent / "VERSION"):
        try:
            v = cand.read_text("utf-8").strip()
            if v:
                return v
        except Exception:
            pass
    return "1.2.2"


APP_VERSION = _read_app_version()

HERE = Path(__file__).resolve().parent
WEB = HERE / "web"
LOGS = HERE / "logs"
DIAG = LOGS / "metrics-latest.json"
DL_STATE = {"active": False, "file": None, "total": 0, "got": 0, "error": None,
            "done": False, "pkg": None, "started": 0}
DL_LOCK = threading.Lock()
KERNELS = HERE / "kernels"
PACKAGES = HERE / "packages"
MODELS = HERE / "models"
TEMPLATES_DIR = HERE / "templates"
ENGINES_DIR = HERE / "engines"
CONFIG_PATH = HERE / "config.json"
METRICS_PS1 = HERE / "collect_metrics.ps1"
sys.path.insert(0, str(HERE))
import engines
import ggufgen  # noqa: E402

LOGS.mkdir(parents=True, exist_ok=True)
LOG_FILE = LOGS / "manager.log"


def log(msg):
    """管理器自身日志：logs/manager.log（带时间戳，供自动恢复/巡检追踪）。"""
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


def _rotate_logs(keep=20):
    """日志轮转：logs/ 下按修改时间保留最近 keep 个 *.log，其余删除。

    每次引擎启停与管理器启动时各调一次，避免 loom-serve-*.log 无限增长。
    """
    try:
        files = sorted(
            (p for p in LOGS.glob("*.log") if p.is_file()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for p in files[keep:]:
            try:
                p.unlink()
            except Exception:
                pass
    except Exception as e:
        log("_rotate_logs 失败: %s" % e)


_rotate_logs()
(KERNELS / "templates").mkdir(parents=True, exist_ok=True)
(KERNELS / "out").mkdir(parents=True, exist_ok=True)
PACKAGES.mkdir(parents=True, exist_ok=True)

def _detect_loom_dir():
    """自动寻找本机 loom-serve.exe 所在目录（Lemonade 缓存 / 项目内副本）。"""
    cands = []
    la = os.environ.get("LOCALAPPDATA") or ""
    if la:
        cands.append(Path(la) / "Lemonade" / "bin" / "loom" / "releases")
    cands += [Path.home() / ".cache" / "lemonade" / "bin" / "loom" / "releases",
              Path.home() / "_gufo_lm"]
    for c in cands:
        try:
            for d in sorted(c.iterdir(), reverse=True):
                if (d / "loom-serve.exe").is_file():
                    return str(d)
        except Exception:
            pass
    return ""


def _detect_hf_hub():
    """自动定位 HuggingFace 缓存目录。"""
    cands = []
    hf = os.environ.get("HF_HOME") or ""
    if hf:
        cands.append(Path(hf) / "hub")
    cands.append(Path.home() / ".cache" / "huggingface" / "hub")
    for c in cands:
        try:
            if c.is_dir():
                return str(c)
        except Exception:
            pass
    return ""


DEFAULT_DEVICE = "amdgpu://?completion_spin_ns=4294967295"
DEFAULT_CONFIG = {
    "loom_dir": _detect_loom_dir(),
    "lang": "zh",
    "manager_port": 8788,
    "serve_port": 18080,
    "device": DEFAULT_DEVICE,
    "default_engine": "loom",
    "llama_server": "",
    "package_dirs": [d for d in [_detect_hf_hub()] if d],
    "generated_dir": str(PACKAGES),
    "hidden_packages": [],
    "templates_dir": str(TEMPLATES_DIR),
    "repo": "hf",
    "theme": "dark",
    "gen_context": 32768,
    "serve": {"auto_recover": True, "auto_recover_cooldown": 90, "memory_bytes_gb": 0},
    "download_dir": "",
    "engine_dir": str(ENGINES_DIR),
    "auto_update_engines": True,
    "chat": {
        "temperature": 0.7,
        "top_p": 0.95,
        "max_tokens": -1,
        "thinking": True,
    },
}

CONFIG_LOCK = threading.Lock()
SERVE = {
    "proc": None,
    "port": None,
    "device": None,
    "pkg": None,
    "started_at": None,
    "log_file": None,
    "recovering": False,
    "last_recover": 0.0,
}
SERVE_LOCK = threading.RLock()  # RLock: serve_start 等待循环内会重入调用 serve_status()
PKG_CACHE = {"at": 0.0, "data": None}
PKG_LOCK = threading.Lock()


# ------------------------------------------------------------------ config
def _ensure_config_file():
    """首次运行写一份 config.json，避免用户改动后无处落脚。"""
    if CONFIG_PATH.exists():
        return
    try:
        CONFIG_PATH.write_text(json.dumps(DEFAULT_CONFIG, ensure_ascii=False, indent=2), "utf-8")
    except Exception as e:
        print("[config] write default failed: %s" % e)


def load_config():
    _ensure_config_file()
    cfg = dict(DEFAULT_CONFIG)
    try:
        if CONFIG_PATH.exists():
            user = json.loads(CONFIG_PATH.read_text("utf-8"))
            _deep_merge(cfg, user)
    except Exception as e:
        print(f"[config] load failed: {e}")
    return cfg


def _deep_merge(dst, src):
    for k, v in src.items():
        if isinstance(v, dict) and isinstance(dst.get(k), dict):
            _deep_merge(dst[k], v)
        else:
            dst[k] = v


def save_config(cfg):
    with CONFIG_LOCK:
        CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), "utf-8")


# ------------------------------------------------------------------ helpers
def loom_dir():
    return Path(load_config()["loom_dir"])


NOWIN = 0x08000000  # CREATE_NO_WINDOW：pythonw 下也不弹控制台窗口


def exe(name):
    return str(loom_dir() / name)


def run_capture(args, cwd=None, timeout=300):
    """返回 (returncode, stdout, stderr)。"""
    try:
        p = subprocess.run(
            args,
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            creationflags=NOWIN,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        return p.returncode, p.stdout or "", p.stderr or ""
    except subprocess.TimeoutExpired as e:
        return 124, str(e.stdout or ""), "timeout"
    except FileNotFoundError as e:
        return 127, "", f"文件不存在: {e}"
    except Exception as e:
        return 1, "", str(e)


def http_get(url, timeout=3):
    req = urllib.request.Request(url)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, r.read()


def port_in_use(port):
    import socket

    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", port))
        return False
    except OSError:
        return True
    finally:
        s.close()


# ------------------------------------------------------------------ packages
def _read_json(path):
    try:
        return json.loads(Path(path).read_text("utf-8"))
    except Exception:
        return None


def _dir_size(path):
    try:
        total = 0
        for f in Path(path).rglob("*"):
            if f.is_file():
                total += f.stat().st_size
        return total
    except Exception:
        return 0


def scan_packages(force=False):
    """扫描配置目录下所有 Loom 模型包。结果缓存 15s。"""
    with PKG_LOCK:
        if not force and PKG_CACHE["data"] is not None and time.time() - PKG_CACHE["at"] < 15:
            return PKG_CACHE["data"]
        cfg = load_config()
        found = []
        seen = set()
        for base in cfg.get("package_dirs", []):
            base = Path(base)
            if not base.is_dir():
                continue
            # 1) 直接是包目录
            if (base / "model.json").is_file():
                _add_pkg(found, seen, base, prefix="")
            # 2) HF 缓存: models--<org>--<name>/snapshots/<rev>/
            for d in base.glob("models--*"):
                for snap in (d / "snapshots").glob("*"):
                    if (snap / "model.json").is_file():
                        _add_pkg(found, seen, snap, prefix=d.name.replace("models--", "").replace("--", "/"))
        # 3) 生成/导入目录（本管理器输出，也常是 Loom 包根）
        gen = cfg.get("generated_dir")
        if gen and Path(gen).is_dir():
            for d in Path(gen).iterdir():
                if d.is_dir() and (d / "model.json").is_file():
                    _add_pkg(found, seen, d, prefix="")
        # 外部路径（非本管理器生成/导入目录）标记 + 过滤用户已“移除”的项
        try:
            hidden = {str(Path(h).resolve()).lower() for h in (load_config().get("hidden_packages") or [])}
        except Exception:
            hidden = set()
        found = [p for p in found if str(Path(p["path"]).resolve()).lower() not in hidden]
        found.sort(key=lambda x: (-x["mtime"], x["id"]))
        # 去重：仅同一 HF 缓存仓库的多个 snapshot 只保留最新（不同目录/不同量化的包互不影响）
        def _dedupe_key(p):
            try:
                rp = str(Path(p["path"]).resolve())
            except Exception:
                return p["path"].lower()
            low = rp.lower()
            if os.sep + "snapshots" + os.sep in low and "models--" in low:
                return low.split(os.sep + "snapshots" + os.sep)[0]
            return low
        by_id = {}
        for p in found:
            by_id.setdefault(_dedupe_key(p), []).append(p)
        deduped = []
        for items in by_id.values():
            items.sort(key=lambda x: -x["mtime"])
            deduped.append(items[0])
        deduped.sort(key=lambda x: (-x["mtime"], x["id"]))
        # 同名不同量化的包：显示名追加量化/体积后缀，避免列表里看起来重复
        _cnt = {}
        for _p in deduped:
            _cnt[_p["name"]] = _cnt.get(_p["name"], 0) + 1
        for _p in deduped:
            if _cnt.get(_p["name"], 0) > 1:
                _q = (_p.get("quant") or "").strip()
                _sfx = _q if _q else _p.get("size_label") or ""
                if _sfx and not str(_p["name"]).endswith("(" + _sfx + ")"):
                    _p["name"] = "%s (%s)" % (_p["name"], _sfx)
        found = deduped
        PKG_CACHE["at"] = time.time()
        PKG_CACHE["data"] = found
        return found


def invalidate_packages():
    with PKG_LOCK:
        PKG_CACHE["at"] = 0.0
        PKG_CACHE["data"] = None


def _estimate_mem(llm_cfg, weights, ctx_hint=None):
    """按包的预设上下文（缺省 gen_context）估算加载内存（字节），返回 (bytes, ctx)。"""
    try:
        ctx = int(llm_cfg.get("context_length") or 0)
        if not ctx or not weights:
            return 0, 0
        layers = int(llm_cfg.get("layers") or 0) or 32
        kv_layers = int(llm_cfg.get("kv_layers") or 0) or layers
        kvh = int(llm_cfg.get("kv_heads") or 4)
        hd = int(llm_cfg.get("head_dim") or 128)
        try:
            _gc = int(ctx_hint or load_config().get("gen_context") or 32768)
        except Exception:
            _gc = 32768
        use = min(ctx, _gc)
        kv = kv_layers * kvh * hd * 2 * 2 * use  # f16 K+V
        return int(weights + kv + 2 * 1024 ** 3), use
    except Exception:
        return 0, 0



def _managed_roots():
    roots = []
    for r in (PACKAGES, Path(load_config().get("generated_dir") or str(PACKAGES)), MODELS):
        try:
            roots.append(Path(r).resolve())
        except Exception:
            pass
    return roots


def _is_managed(pkg):
    """包目录是否位于本管理器管辖的目录（packages/、生成目录、models/）之下。"""
    try:
        p = Path(pkg).resolve()
    except Exception:
        return False
    return any(p == r or str(p).startswith(str(r) + os.sep) for r in _managed_roots())


def _add_pkg(found, seen, snap, prefix):
    key = str(snap.resolve()).lower()
    if key in seen:
        return
    seen.add(key)
    mj = _read_json(snap / "model.json") or {}
    info = _read_json(snap / "info.json") or {}
    card = info.get("card", {}) or {}
    mid = (mj.get("model", {}) or {}).get("id") or prefix or snap.name
    name = (mj.get("model", {}) or {}).get("name") or mid
    params = (snap / "parameter")
    has_weights = params.is_dir() and any(
        f.is_file() and f.suffix.lower() == ".gguf" for f in params.glob("*")
    )
    size = _dir_size(params) if has_weights else _dir_size(snap)
    feats = (card.get("features", {}) or {})

    def _feat(key):
        f = feats.get(key) or {}
        if not isinstance(f, dict):
            return None, None
        return f.get("status"), f.get("value")

    st_ctx, ctxv = _feat("context")
    try:
        ctx = int((ctxv or {}).get("native") or 0) if st_ctx == "yes" else 0
    except Exception:
        ctx = 0
    st_think, _ = _feat("thinking")
    st_tool, _ = _feat("tool_calling")
    st_spec, specv = _feat("speculative_decoding")
    st_img, _ = _feat("image_input")
    try:
        _vis_decl = bool((((mj.get("services") or {}).get("chat") or {}).get("components") or {}).get("image")) or bool(
            ((mj.get("variants") or {}).get("gguf", {}).get("services", {}).get("chat") or {}).get("parameters", {}).get("vision"))
    except Exception:
        _vis_decl = False
    progs = []
    pdir = snap / "program"
    if pdir.is_dir():
        progs = sorted(f.name for f in pdir.iterdir() if f.suffix == ".loom")
    llm_cfg = _read_json(snap / "llm_config.json") or {}
    gen_meta = _read_json(snap / "loomgen.json") or {}
    gguf_files = [f for f in params.glob("*.gguf")] if params.is_dir() else []
    # 主权重 = 除 MTP/视觉/投机头之外最大的 GGUF（投机头更小，避免误判量化类型）
    cands = [f for f in gguf_files
             if not f.name.lower().startswith(("mtp-", "nextn-"))
             and "mmproj" not in f.name.lower()
             and not re.search(r"dflash|draft", f.name, re.I)]
    main_file = max(cands, key=lambda f: f.stat().st_size) if cands else None
    main_gguf = main_file.name if main_file else ""
    quant = ""
    if main_gguf:
        mq = re.search(r"(?:^|[-_.])(Q\d+_K_[A-Z]+|Q\d+_0|Q\d+_\d+|IQ\d+_[A-Z0-9_]+|BF16|F16|F32)(?:[-_.]|$)", main_gguf, re.I)
        quant = mq.group(1).upper() if mq else ""
    mem_card = int(card.get("memory_bytes") or 0)
    _pres = ((mj.get("presets") or {}).get("chat") or {}).get("execution") or {}
    _pres_ctx = int(_pres.get("context_capacity") or 0)
    mem_est, est_ctx = _estimate_mem(llm_cfg, size, _pres_ctx or None) if (has_weights and not mem_card) else (0, 0)
    found.append(
        {
            "id": mid,
            "name": name,
            "rev": snap.name,
            "path": str(snap),
            "has_weights": has_weights,
            "has_program": bool(progs),
            "has_model_json": True,
            "external": not _is_managed(snap),
            "can_generate": bool(has_weights),
            "gguf_path": _main_gguf_of(snap) if has_weights else "",
            "imported": gen_meta.get("status") == "imported",
            "arch": llm_cfg.get("arch") or "",
            "quant": quant,
            "size_bytes": size,
            "size_label": _human(size),
            "context": ctx,
            "context_capacity": _pres_ctx or 0,
            "memory_bytes": mem_card or mem_est,
            "memory_source": "card" if mem_card else ("estimate" if mem_est else ""),
            "memory_est_ctx": est_ctx,
            "features": {
                "thinking": st_think == "yes",
                "tools": st_tool == "yes",
                "speculative": ((specv or {}).get("method") or "") if st_spec == "yes" else "",
                "image": (st_img == "yes") or _vis_decl,
            },
            "programs": progs,
            "mtime": (snap / "model.json").stat().st_mtime,
        }
    )


def _main_gguf_of(pkg_dir):
    """取包参数目录中的主 GGUF（排除 mtp/nextn/mmproj/dflash/draft 辅助件，取最大）。"""
    try:
        cands = []
        for f in (Path(pkg_dir) / "parameter").glob("*.gguf"):
            n = f.name.lower()
            if n.startswith(("mtp-", "nextn-")) or "mmproj" in n or "dflash" in n or "draft" in n:
                continue
            cands.append(f)
        if not cands:
            return ""
        cands.sort(key=lambda f: -f.stat().st_size)
        return str(cands[0])
    except Exception:
        return ""


def _human(n):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024.0


# ------------------------------------------------------------------ serve
def _tail(path, n=200):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
        return "".join(lines[-n:])
    except Exception:
        return ""


_STATUS_CACHE = {"ts": 0.0, "port": None, "data": None}


def _http_raw_get(port, path, timeout=1.0):
    """极简 HTTP GET（只用于 /v1/status、/ready 这类小响应），返回 (code, text)。"""
    import socket as _socket
    sock = _socket.create_connection(("127.0.0.1", int(port)), timeout=timeout)
    try:
        sock.sendall(("GET %s HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n" % path).encode())
        sock.settimeout(timeout)
        buf = b""
        while len(buf) < 262144:
            chunk = sock.recv(16384)
            if not chunk:
                break
            buf += chunk
    finally:
        sock.close()
    head, _, body = buf.partition(b"\r\n\r\n")
    code = 0
    m = re.match(rb"HTTP/\d\.\d (\d+)", head or b"")
    if m:
        code = int(m.group(1))
    return code, body.decode("utf-8", "replace")


def _probe_status(port, ttl=2.0):
    """解析 loom-serve /v1/status：已准备模型、注册错误、弹性池上限（字节）。"""
    now = time.time()
    if _STATUS_CACHE["port"] == port and now - _STATUS_CACHE["ts"] < ttl:
        return _STATUS_CACHE["data"]
    data = None
    try:
        code, body = _http_raw_get(port, "/v1/status", 1.2)
        if code == 200:
            doc = json.loads(body)
            models = []
            for m in doc.get("data") or []:
                loom = m.get("loom") or {}
                params = (m.get("parameters") or {}).get("primary") or {}
                models.append({
                    "id": m.get("id"),
                    "registration": loom.get("registration") or "",
                    "context_length": m.get("context_length"),
                    "max_output_tokens": (m.get("limits") or {}).get("max_output_tokens"),
                    "reserved_bytes": params.get("reserved_bytes"),
                    "error": loom.get("error"),
                })
            pool_limit = None
            try:
                pools = ((doc.get("server") or {}).get("resources") or {}).get("pools") or []
                if pools:
                    pool_limit = ((pools[0].get("memory") or {}).get("retained") or {}).get("limit_bytes")
            except Exception:
                pool_limit = None
            data = {"models": models, "pool_limit_bytes": pool_limit}
        elif code in (503, 0):
            data = {"models": [], "pool_limit_bytes": None}
    except Exception:
        data = None
    _STATUS_CACHE.update({"ts": now, "port": port, "data": data})
    return data


_HW_CACHE = {"ts": 0.0, "data": None}




def _sibling_mtp(source, repo, file):
    """在同仓库里找与该 GGUF 配套的 MTP 草稿头（mtp*/nextn*）。"""
    try:
        files = ggufgen.list_repo_files(source, repo) or []
    except Exception:
        return []
    names = []
    for f in files:
        nm = f.get("name") if isinstance(f, dict) else str(f)
        if not nm or not nm.lower().endswith(".gguf"):
            continue
        b = Path(nm).name.lower()
        if b.startswith(("mtp-", "mtp_", "nextn-", "nextn_")):
            names.append(nm)
    # 同量化优先级：文件名里含有主文件的量化标记（如 q4_k_m / q8_0）
    stem = Path(file).name.lower()
    toks = [t for t in ("q8_0", "q4_k_m", "q4_k_s", "q6_k", "f16", "bf16") if t in stem]
    if toks:
        names.sort(key=lambda n: 0 if toks[0] in n.lower() else 1)
    return names[:2]


def _download_aux(source, repo, name, dest_dir):
    """下载辅助文件（MTP/视觉投影器），失败不影响主流程。"""
    try:
        dest = Path(dest_dir) / Path(name).name
        if dest.exists() and dest.stat().st_size > 0:
            return {"ok": True, "path": str(dest), "skipped": True}
        r = ggufgen.download_file(source, repo, name, dest)
        log("[aux] %s -> %s (%s)" % (name, dest, "ok" if r.get("ok") else r.get("error")))
        return r
    except Exception as e:
        log("[aux] 下载 %s 失败: %s" % (name, e))
        return {"ok": False, "error": str(e)}


def _download_worker(source, repo, file, dest_dir):
    """后台下载：分片并发拉取（ggufgen.download_file），并暴露速度/ETA/来源给前端。"""
    try:
        dl = ggufgen.download_file
    except Exception as e:
        with DL_LOCK:
            DL_STATE.update({"active": False, "error": "ggufgen 下载不可用: %s" % e})
        return
    dest = Path(dest_dir) / Path(file).name
    t0 = time.time()
    hist = {"last_ts": t0, "last_got": 0, "speed": 0.0}

    def prog(got, total):
        now = time.time()
        with DL_LOCK:
            dt = now - hist["last_ts"]
            if dt >= 0.4:
                inst = max(0.0, (got - hist["last_got"]) / dt)
                # 指数平滑，避免分片抖动导致的数字狂跳
                prev = DL_STATE.get("speed") or 0.0
                hist["speed"] = inst if not prev else (prev * 0.6 + inst * 0.4)
                hist["last_ts"] = now
                hist["last_got"] = got
            DL_STATE.update({
                "got": got,
                "total": total or DL_STATE.get("total") or 0,
                "speed": round(hist["speed"], 1),
                "at": now,
            })

    with DL_LOCK:
        DL_STATE.update({"active": True, "file": str(dest), "got": 0, "total": 0,
                         "error": None, "done": False, "pkg": None,
                         "source": source, "repo": repo, "relpath": file,
                         "speed": 0.0, "started": time.time(), "at": time.time()})
    log("开始下载 [%s] %s :: %s -> %s" % (source, repo, file, dest))
    try:
        r = ggufgen.download_file(source, repo, file, dest, progress=prog)
    except Exception as e:
        r = {"ok": False, "error": "下载异常: %s" % e}
    if not r.get("ok"):
        with DL_LOCK:
            DL_STATE.update({"active": False, "error": r.get("error"), "speed": 0.0})
        log("下载失败 [%s] %s :: %s" % (source, repo, r.get("error")))
        return
    with DL_LOCK:
        DL_STATE.update({"speed": 0.0, "at": time.time()})
    # 下载完自动导入为模型包（仅 .gguf：建包 + 链接权重，之后可一键生成算子）
    base = Path(dest).name.lower()
    if not base.endswith(".gguf"):
        with DL_LOCK:
            DL_STATE.update({"pkg": str(dest), "done": True, "active": False, "speed": 0.0})
        return
    # 同步下载配套 MTP 草稿头（mtp*/nextn*），生成算子时自动启用投机解码
    mtps = _sibling_mtp(source, repo, file)
    if mtps:
        with DL_LOCK:
            DL_STATE["aux"] = "同步下载 MTP: %s" % ", ".join(Path(x).name for x in mtps)
        for i, nm in enumerate(mtps, 1):
            with DL_LOCK:
                DL_STATE["aux"] = "同步下载 MTP %d/%d: %s" % (i, len(mtps), Path(nm).name)
            _download_aux(source, repo, nm, dest_dir)
        with DL_LOCK:
            DL_STATE["aux"] = None

    if "mmproj" in base or base.startswith("mtp-") or base.startswith("mtp_"):
        # 辅助文件（视觉投影器 / MTP 草稿头）：只下载，不建包
        with DL_LOCK:
            DL_STATE.update({"pkg": "已下载（辅助文件，不生成模型包）",
                             "done": True, "active": False, "speed": 0.0})
        return
    try:
        with DL_LOCK:
            DL_STATE["pkg"] = "importing"
        res = ggufgen.import_model(str(dest), str(PACKAGES), name=Path(dest).stem)
        if isinstance(res, dict) and res.get("ok"):
            name = res.get("name") or res.get("slug") or ""
            if not name:
                name = Path(str(res.get("dir") or res.get("package") or dest)).name
            with DL_LOCK:
                DL_STATE.update({"pkg": name})
            invalidate_packages()
        else:
            with DL_LOCK:
                DL_STATE["error"] = "下载完成但导入失败: %s" % (res.get("error") if isinstance(res, dict) else res)
    except Exception as e:
        with DL_LOCK:
            DL_STATE["error"] = "导入异常: %s" % e
    with DL_LOCK:
        DL_STATE.update({"active": False, "done": True})


def models_delete(path):
    """删除/移除模型包。

    - 位于 packages/、生成目录、models/ 下的包：删除目录（含权重）。
    - 其它路径（如用户配置的额外模型目录、HF 缓存、共享目录）：只从列表移除
      （写入 config.hidden_packages），不删除模型文件——模型可能被别的引擎复用。
    """
    try:
        p = Path(str(path or "")).resolve()
    except Exception as e:
        return {"ok": False, "error": str(e)}
    if not p.exists():
        return {"ok": False, "error": "目录不存在"}
    if not (p / "model.json").is_file() and not (p / "config.json").is_file():
        return {"ok": False, "error": "不是模型包目录（缺 model.json），拒绝删除"}
    # 正在运行的包不允许删除/移除
    try:
        st = serve_status()
        cp = st.get("pkg") or ""
        running = {str(Path(cp).resolve()).lower()} if cp else set()
        for m in st.get("models") or []:
            if m.get("pkg"):
                running.add(str(Path(m["pkg"]).resolve()).lower())
        if st.get("phase") == "running" and str(p).lower() in running:
            return {"ok": False, "error": "该模型正在运行，请先卸载"}
    except Exception:
        pass

    if _is_managed(p):
        try:
            shutil.rmtree(p, ignore_errors=False)
        except Exception as e:
            return {"ok": False, "error": "删除失败: %s" % e}
        invalidate_packages()
        return {"ok": True, "path": str(p), "removed_files": True}

    # 外部路径：只移除配置/列表项，不动文件
    try:
        cfg = load_config()
        hidden = [h for h in (cfg.get("hidden_packages") or []) if str(Path(h).resolve()).lower() != str(p).lower()]
        hidden.append(str(p))
        cfg["hidden_packages"] = hidden
        save_config(cfg)
    except Exception as e:
        return {"ok": False, "error": "移除失败: %s" % e}
    invalidate_packages()
    return {
        "ok": True,
        "path": str(p),
        "removed_files": False,
        "note": "外部路径：仅从列表移除，未删除模型文件（可重新添加目录恢复显示）",
    }


def models_unhide(path):
    """把“仅移除列表”的外部模型恢复显示。"""
    try:
        p = Path(str(path or "")).resolve()
        cfg = load_config()
        hidden = [h for h in (cfg.get("hidden_packages") or [])
                  if str(Path(h).resolve()).lower() != str(p).lower()]
        cfg["hidden_packages"] = hidden
        save_config(cfg)
        invalidate_packages()
        return {"ok": True, "hidden": len(hidden)}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def _memory_budget_gb():
    """loom-serve 的显存预算（GB）。0 表示不传 --memory_bytes。

    默认按本机 GPU 显存的 1.5 倍（上限 112GB）——UMA 核显可借用系统内存；
    在 AMD 8060S + 128GB 机器上得到 96GB，与 Lemonade 的设置一致。
    """
    try:
        cfg = load_config()
        v = int((cfg.get("serve") or {}).get("memory_bytes_gb") or 0)
        if v > 0:
            return v
        hw = _hardware_info()
        vram = float(hw.get("vram_total_gb") or 0)
        if vram <= 0:
            return 0
        return min(112, max(48, int(round(vram * 1.5))))
    except Exception:
        return 0


def _hardware_info(ttl=30.0):
    """内存/显存/NPU 硬件信息。WMI 查询较慢，缓存 30 秒。"""
    now = time.time()
    if _HW_CACHE["data"] and now - _HW_CACHE["ts"] < ttl:
        return _HW_CACHE["data"]
    info = {"mem_total_gb": 0.0, "mem_avail_gb": 0.0, "vram_total_gb": 0.0,
            "gpu_shared_gb": 0.0, "gpu_name": "", "npu": ""}
    try:
        import ctypes

        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        ms = MEMORYSTATUSEX()
        ms.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms))
        info["mem_total_gb"] = round(ms.ullTotalPhys / 1024 ** 3, 1)
        info["mem_avail_gb"] = round(ms.ullAvailPhys / 1024 ** 3, 1)
    except Exception:
        pass
    try:
        import winreg

        gpu_name = ""
        vram = 0
        path = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as k:
            for i in range(64):
                try:
                    sub = winreg.EnumKey(k, i)
                except OSError:
                    break
                if not sub.isdigit():
                    continue
                try:
                    with winreg.OpenKey(k, sub) as sk:
                        hw = winreg.QueryValueEx(sk, "HardwareInformation.qwMemorySize")[0]
                        desc = winreg.QueryValueEx(sk, "DriverDesc")[0]
                except OSError:
                    continue
                if not desc or "Microsoft" in desc:
                    continue
                if not gpu_name or int(hw or 0) > vram:
                    gpu_name, vram = desc, int(hw or 0)
        if vram:
            info["vram_total_gb"] = round(vram / 1024 ** 3, 1)
            info["gpu_shared_gb"] = round(max(0.0, vram - info.get("mem_total_gb", 0) * 1024 ** 3) / 1024 ** 3, 1)
        if gpu_name:
            info["gpu_name"] = gpu_name
    except Exception:
        pass
    try:
        code, so, se = run_capture([exe("amdf-info.exe")], timeout=15)
        for line in (so or "").splitlines():
            m = re.match(r"xdna://\d+\s+(.*)$", line.strip())
            if m:
                info["npu"] = m.group(1)
    except Exception:
        pass
    _HW_CACHE.update({"ts": now, "data": info})
    return info


def _pkg_by_model_id(model_id):
    """按模型 id（或包目录名）反查包路径，用于接管场景。"""
    if not model_id:
        return None
    mid = str(model_id).strip().lower()
    try:
        for p in scan_packages():
            if (p.get("id") or "").lower() == mid or Path(p.get("path", "")).name.lower() == mid:
                return p["path"]
    except Exception:
        pass
    return None


def serve_status():
    with SERVE_LOCK:
        eng = SERVE.get("engine") or "loom"
    if eng == "llama":
        return _llama_status()
    cfg = load_config()
    port = int(cfg["serve_port"])
    with SERVE_LOCK:
        p = SERVE["proc"]
        alive = p is not None and p.poll() is None
        state = dict(SERVE)
    st = _probe_status(port)
    models = (st or {}).get("models") or []
    reg_error = None
    for m in models:
        if m.get("error"):
            reg_error = m["error"]
            break
    base = {
        "port": state["port"] or port,
        "device": state["device"] or cfg.get("device"),
        "pkg": state["pkg"],
        "started_at": state["started_at"],
        "log": state["log_file"],
        "log_tail": _tail(state["log_file"]) if state["log_file"] else "",
        "models": models,
        "pool_limit_bytes": (st or {}).get("pool_limit_bytes"),
        "error": reg_error or (None if alive else state.get("error")),
        "instances": _loom_instances_summary(port),
    }
    if not alive and not state["started_at"]:
        # 接管外部遗留的 loom-serve 实例
        if models:
            pkg = state["pkg"] or _pkg_by_model_id(models[0].get("id"))
            pid = None
            try:
                pids = [int(x) for x in (_port_pids(port) or [])]
                pid = pids[0] if pids else None
            except Exception:
                pid = None
            base.update({"phase": "running", "adopted": True, "pid": pid, "pkg": pkg})
            if pkg:
                with SERVE_LOCK:
                    SERVE["pkg"] = pkg
                    SERVE["device"] = SERVE["device"] or cfg.get("device")
            return base
        base.update({"phase": "stopped", "pid": None})
        return base
    # 校正：以引擎实际注册的模型 id 为准，避免 SERVE.pkg 陈旧导致 UI 显示错误的「运行中」卡片
    if alive and models:
        try:
            _id0 = (models[0] or {}).get("id") or ""
            _hit = _pkg_by_model_id(_id0) if _id0 else None
            if _hit:
                base["pkg"] = _hit
                with SERVE_LOCK:
                    SERVE["pkg"] = _hit
                    if not SERVE.get("name"):
                        SERVE["name"] = Path(_hit).name
        except Exception:
            pass
    base.update({
        "phase": "running" if alive else "failed",
        "pid": p.pid if alive else None,
    })
    return base


_METRICS_PREV = {"at": 0.0, "input": 0.0, "output": 0.0, "requests": 0.0, "completed": 0.0}
# 滑动窗口：保留最近 30s 的采样点，用于计算「窗口平均吞吐」，
# 避免浏览器每 2s 轮询时因恰好落在两次采样之间而长期显示 0 tok/s。
_METRICS_HIST = []          # [(ts, output_tok, input_tok, reqs)]
_METRICS_WIN = 10.0         # 窗口秒数


def _parse_prom(text):
    vals = {}
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            key, _, v = line.rpartition(" ")
            vals[key.strip()] = float(v)
        except Exception:
            continue
    return vals


def _metric(vals, name, **labels):
    for k, v in vals.items():
        base, _, _rest = k.partition("{")
        if base != name:
            continue
        if labels and not all(('%s="%s"' % (a, b)) in k for a, b in labels.items()):
            continue
        return v
    return None


def engine_dashboard(port=None):
    """中文「引擎面板」数据：/v1/status（池/设备/模型）+ /metrics（吞吐/队列）。

    对应引擎自带的英文 /dashboard/，但只做本地只读汇总，不依赖 WebSocket。
    """
    cfg = load_config()
    port = int(port or SERVE.get("port") or cfg.get("serve_port"))
    d = {"ok": True, "port": port, "at": time.time(), "running": False}
    try:
        code, body = _http_raw_get(port, "/v1/status", 2.0)
        if code == 200:
            st = json.loads(body)
        else:
            st = None
    except Exception as e:
        st = None
        d["error"] = "引擎不可达: %s" % e
    if st:
        d["running"] = True
        srv = st.get("server") or {}
        res = srv.get("resources") or {}
        d["worker_count"] = srv.get("worker_count")
        d["model_capacity"] = srv.get("model_capacity")
        d["connection_capacity"] = srv.get("connection_capacity")
        pools = []
        for p in (res.get("pools") or []):
            mem = ((p.get("memory") or {}).get("retained") or {})
            stor = ((p.get("memory") or {}).get("storage") or {})
            pools.append({
                "key": p.get("key"),
                "backing": (p.get("memory") or {}).get("backing"),
                "limit": mem.get("limit_bytes") or 0,
                "reserved": mem.get("reserved_bytes") or 0,
                "committed": mem.get("committed_bytes") or 0,
                "cached": mem.get("cached_bytes") or 0,
                "peak": mem.get("peak_bytes") or 0,
                "released": mem.get("released_bytes") or 0,
                "storage": stor.get("committed_bytes") or 0,
            })
        d["pools"] = pools
        devs = []
        for dev in (res.get("devices") or []):
            devs.append({"id": dev.get("id"), "name": dev.get("name"),
                         "driver": dev.get("driver"), "backend": dev.get("backend")})
        d["devices"] = devs
        models = []
        for e in (st.get("data") or []):
            loom = e.get("loom") or {}
            models.append({
                "id": e.get("id"),
                "registration": loom.get("registration"),
                "context_length": e.get("context_length") or 0,
                "max_output_tokens": ((e.get("limits") or {}).get("max_output_tokens") or 0),
                "reserved_bytes": ((loom.get("parameters") or {}).get("reserved_bytes") or 0),
                "error": (loom.get("status") or {}).get("error") if isinstance(loom.get("status"), dict) else None,
            })
        d["models"] = models
    m = serve_metrics(port)
    if m.get("ok"):
        d["throughput"] = {
            "output_tps": m.get("output_tps"), "input_tps": m.get("input_tps"),
            "requests_per_s": m.get("requests_per_s"),
            "output_tokens": m.get("output_tokens"), "input_tokens": m.get("input_tokens"),
            "requests": m.get("requests"), "avg_latency_s": m.get("avg_latency_s"),
        }
        d["activity"] = {
            "active": m.get("active"), "queued": m.get("queued"),
            "completed": m.get("completed"), "requests": m.get("requests"),
        }
    return d


def serve_metrics(port=None):
    """解析 loom-serve /metrics，返回累计值与实时速率（tok/s、请求/s）。"""
    cfg = load_config()
    port = int(port or SERVE.get("port") or cfg.get("serve_port"))
    try:
        code, body = _http_raw_get(port, "/metrics", 1.5)
    except Exception:
        return {"ok": False, "error": "loom-serve /metrics 不可达"}
    if code != 200:
        return {"ok": False, "error": "loom-serve /metrics HTTP %s" % code}
    vals = _parse_prom(body)
    input_tok = _metric(vals, "loom_serve_server_input_tokens_total") or 0.0
    output_tok = _metric(vals, "loom_serve_server_output_tokens_total") or 0.0
    reqs = _metric(vals, "loom_serve_server_requests_total") or 0.0
    done = _metric(vals, "loom_serve_server_completed_total") or 0.0
    active = _metric(vals, "loom_serve_model_active_requests") or 0.0
    queued = _metric(vals, "loom_serve_model_queued_requests") or 0.0
    dur_sum = _metric(vals, "loom_serve_model_request_duration_seconds_sum", outcome="completed") or 0.0
    dur_cnt = _metric(vals, "loom_serve_model_request_duration_seconds_count", outcome="completed") or 0.0
    now = time.time()
    prev = dict(_METRICS_PREV)
    out_tps = in_tps = req_ps = 0.0
    dt = now - (prev["at"] or now)
    if prev["at"] and dt > 0.3:
        out_tps = max(0.0, (output_tok - prev["output"]) / dt)
        in_tps = max(0.0, (input_tok - prev["input"]) / dt)
        req_ps = max(0.0, (reqs - prev["requests"]) / dt)
    _METRICS_PREV.update({"at": now, "input": input_tok, "output": output_tok,
                          "requests": reqs, "completed": done})
    # 滑动窗口平均速率（10s）
    try:
        _METRICS_HIST.append((now, output_tok, input_tok, reqs))
        while _METRICS_HIST and now - _METRICS_HIST[0][0] > 45:
            _METRICS_HIST.pop(0)
        base = None
        for ts, o, i2, r in reversed(_METRICS_HIST):
            if now - ts >= _METRICS_WIN:
                base = (ts, o, i2, r)
                break
        if base is None and len(_METRICS_HIST) > 1:
            base = _METRICS_HIST[0]
        if base:
            bts, bo, bi, br = base
            span = max(0.5, now - bts)
            w_out = max(0.0, (output_tok - bo) / span)
            w_in = max(0.0, (input_tok - bi) / span)
            w_req = max(0.0, (reqs - br) / span)
            if w_out > 0:
                out_tps = w_out
            if w_in > 0:
                in_tps = w_in
            if w_req > 0:
                req_ps = w_req
    except Exception:
        pass
    return {
        "ok": True,
        "port": port,
        "output_tps": round(out_tps, 1),
        "input_tps": round(in_tps, 1),
        "requests_per_s": round(req_ps, 3),
        "input_tokens": int(input_tok),
        "output_tokens": int(output_tok),
        "requests": int(reqs),
        "completed": int(done),
        "active": int(active),
        "queued": int(queued),
        "avg_latency_s": round(dur_sum / dur_cnt, 3) if dur_cnt else None,
        "sampled_at": now,
    }


def _run_text(args, timeout=15):
    """跑命令并按 OEM/GBK 回退解码（pythonw 下 netstat/tasklist 输出非 UTF-8）。"""
    try:
        r = subprocess.run(args, capture_output=True, timeout=timeout, creationflags=NOWIN)
    except Exception:
        return ""
    raw = r.stdout or b""
    for enc in ("utf-8", "gbk", "latin-1"):
        try:
            return raw.decode(enc)
        except Exception:
            continue
    return raw.decode("utf-8", "replace")


def _port_pids(port):
    """列出监听指定端口的 pid（netstat 解析，Windows）。"""
    try:
        out = _run_text(["netstat", "-ano", "-p", "TCP"], timeout=15)
    except Exception:
        return []
    pids = set()
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[3].upper() == "LISTENING" and parts[1].endswith(":" + str(port)):
            try:
                pids.add(int(parts[4]))
            except ValueError:
                pass
    return sorted(pids)


def _pid_image(pid):
    """取进程镜像名（tasklist 失败时回退 PowerShell/CIM）。"""
    try:
        out = _run_text(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], timeout=10)
        for ln in (out or "").splitlines():
            ln = ln.strip()
            if ln.startswith('"'):
                return ln.split('","')[0].strip('"').lower()
    except Exception:
        pass
    try:
        ps = ("(Get-CimInstance Win32_Process -Filter 'ProcessId=%d').Name" % pid)
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                             capture_output=True, text=True, timeout=15,
                             creationflags=NOWIN).stdout
        if (out or "").strip():
            return out.strip().lower()
    except Exception:
        pass
    return ""


def _kill_pid(pid):
    try:
        subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True, timeout=10,
                       creationflags=NOWIN)
    except Exception:
        pass
    time.sleep(0.3)
    if _pid_image(pid):
        try:
            subprocess.run(["powershell", "-NoProfile", "-Command",
                            f"Stop-Process -Id {pid} -Force -ErrorAction SilentlyContinue"],
                           capture_output=True, timeout=15, creationflags=NOWIN)
        except Exception:
            pass
    return True



LLAMA_CANDIDATES = [
    str(Path.home() / ".cache/lemonade/bin/llamacpp/rocm-stable/llama-server.exe"),
    str(Path.home() / "_gufo_lm/llama-server.exe"),
]


def llama_server_exe():
    """定位 llama-server.exe：优先配置项，其次常见安装位置。"""
    cfg = load_config()
    cand = cfg.get("llama_server")
    if cand and Path(cand).is_file():
        return cand
    for c in LLAMA_CANDIDATES:
        if Path(c).is_file():
            return c
    try:
        import shutil as _sh
        w = _sh.which("llama-server")
        if w:
            return w
    except Exception:
        pass
    return ""



# ============================================================ 组件与更新
LEMONADE_BASE = "http://127.0.0.1:13305"
_COMP_CACHE = {"ts": 0.0, "data": None, "err": ""}


def _http_json(url, timeout=10, body=None, method=None):
    """极简 JSON HTTP 客户端（GET/POST），返回解析后的对象。"""
    data = None
    headers = {"User-Agent": "loom-gui/1.0", "Accept": "application/json"}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method or ("POST" if data else "GET"))
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _lemonade_info(ttl=15):
    """读取 Lemonade 的 system-info（含 recipes: 各后端最新版本与安装状态）。"""
    now = time.time()
    if _COMP_CACHE["data"] is not None and now - _COMP_CACHE["ts"] < ttl:
        return _COMP_CACHE["data"]
    try:
        d = _http_json(LEMONADE_BASE + "/api/v1/system-info", 8)
        _COMP_CACHE.update({"ts": now, "data": d, "err": ""})
    except Exception as e:
        _COMP_CACHE.update({"ts": now, "data": None, "err": str(e)[:200]})
    return _COMP_CACHE["data"]


def _exe_version(exe, pattern, args=("--version",), timeout=12):
    if not exe or not Path(exe).is_file():
        return ""
    try:
        code, so, se = run_capture([exe] + list(args), timeout=timeout)
        txt = (so or "") + (se or "")
        m = re.search(pattern, txt)
        return (m.group(1) if m else "").strip()
    except Exception:
        return ""


def _comp_local():
    cfg = load_config()
    loom_dir = Path(cfg.get("loom_dir") or "")
    loom_ver = ""
    vf = loom_dir / "version.txt"
    if vf.is_file():
        try:
            loom_ver = vf.read_text("utf-8", errors="replace").strip()
        except Exception:
            loom_ver = ""
    if not loom_ver:
        loom_ver = _exe_version(str(loom_dir / "loom-serve.exe"), r"loom-serve\s+(v?[0-9][\w.\-]*)")
    if loom_ver and not loom_ver.startswith("v"):
        loom_ver = "v" + loom_ver
    llama_exe = llama_server_exe()
    llama_ver = ""
    if llama_exe and Path(llama_exe).is_file():
        try:
            code, so, se = run_capture([llama_exe, "--version"], timeout=12)
            txt = (so or "") + (se or "")
            m = re.search(r"build\s+(\d+)", txt)
            if m:
                llama_ver = "b" + m.group(1)
            else:
                m = re.search(r"\b(b\d{4,})\b", txt)
                llama_ver = m.group(1) if m else ""
        except Exception:
            llama_ver = ""
    return {"loom": {"version": loom_ver, "path": str(loom_dir)}, 
            "llama": {"version": llama_ver, "path": llama_exe or ""}}


def components_status():
    loc = _comp_local()
    info = _lemonade_info()
    out = {"lemonade": {"reachable": bool(info), "error": _COMP_CACHE.get("err", "")},
           "loom": dict(loc["loom"]), "llama": dict(loc["llama"])}
    recipes = (info or {}).get("recipes") or {}
    m = {"loom": ("loom", "hrx"), "llama": ("llamacpp", "rocm")}
    for key, (recipe, backend) in m.items():
        b = ((recipes.get(recipe) or {}).get("backends") or {}).get(backend) or {}
        latest = b.get("version") or ""
        state = b.get("state") or ""
        cur = (out[key].get("version") or "").lower()
        lat = latest.lower()
        updatable = bool(latest) and cur and cur != lat
        if not cur and latest:
            updatable = True
        out[key].update({"latest": latest, "state": state,
                         "updatable": updatable,
                         "release_url": b.get("release_url") or "",
                         "download": b.get("download_filename") or ""})
    return out


def component_upgrade(name):
    """通过 Lemonade 的 install 接口升级指定组件（Lemonade 负责下载与校验）。"""
    recipe, backend = {"loom": ("loom", "hrx"), "llama": ("llamacpp", "rocm")}.get(name, ("", ""))
    if not recipe:
        return {"ok": False, "error": "未知组件: %s" % name}
    if not _lemonade_info(ttl=0):
        return {"ok": False, "error": "Lemonade 未运行（%s 不可达），无法自动升级；请先启动 Lemonade。" % LEMONADE_BASE}
    try:
        r = _http_json(LEMONADE_BASE + "/api/v1/install", timeout=900,
                       body={"recipe": recipe, "backend": backend})
    except Exception as e:
        return {"ok": False, "error": "安装请求失败: %s" % str(e)[:300]}
    _COMP_CACHE["ts"] = 0.0
    return {"ok": True, "data": r, "component": name}


def _pkg_ctx(pkg_path):
    """从包 presets 或 llm_config 取上下文长度（llama 用）。"""
    try:
        mj = json.loads((Path(pkg_path) / "model.json").read_text("utf-8"))
        exe = (((mj.get("presets") or {}).get("chat") or {}).get("execution") or {})
        if exe.get("context_capacity"):
            return int(exe["context_capacity"])
    except Exception:
        pass
    try:
        c = json.loads((Path(pkg_path) / "llm_config.json").read_text("utf-8"))
        if c.get("context_length"):
            return int(c["context_length"])
    except Exception:
        pass
    return 8192

def _stability_shadow(pkg, ctx=None, prefill=512):
    """给模型包做一份「稳定模式」影子包：junction 复用 parameter/program，
    只改 model.json 的上下文/预填充/投机深度，用于绕过 GPU 驱动 DATA_LOSS。"""
    import json as _json, subprocess as _sp
    from pathlib import Path as _P
    src = _P(pkg)
    _base = src.name[11:] if src.name.startswith("_stability_") else src.name
    dst = _P(load_config().get("generated_dir") or (HERE / "packages")) / ("_stability_" + _base)
    try:
        dst.mkdir(parents=True, exist_ok=True)
        for f in ("model.json", "llm_config.json", "tokenizer.json", "weights.loom",
                  "head_weights.loom", "weights_r9700.loom", "head_weights_r9700.loom",
                  "info.json", "config.json"):
            sp = src / f
            if sp.exists():
                (dst / f).write_bytes(sp.read_bytes())
        for sub in ("parameter", "program"):
            tgt = src / sub
            if tgt.exists():
                link = dst / sub
                if link.exists():
                    try:
                        link.rmdir()
                    except Exception:
                        pass
                _sp.run(["cmd", "/c", "mklink", "/J", str(link), str(tgt)],
                        capture_output=True)
        mj = dst / "model.json"
        d = _json.loads(mj.read_text("utf-8"))
        ex = ((d.get("presets") or {}).get("chat") or {}).get("execution")
        if isinstance(ex, dict):
            if ctx:
                ex["context_capacity"] = min(int(ex.get("context_capacity") or ctx), ctx)
            ex["prefill_capacity"] = min(int(ex.get("prefill_capacity") or prefill), prefill)
            ex["draft_depth"] = 0
        mj.write_text(_json.dumps(d, ensure_ascii=False, indent=1), "utf-8")
        log("[stability] 影子包: %s (ctx=%d, prefill=%d, draft=0)" % (dst, ctx, prefill))
        return str(dst)
    except Exception as e:
        log("[stability] 影子包失败: %s" % e)
        return str(src)



def _pkg_weights_bytes(pkg_dir):
    """包内参数文件总大小（GB）。"""
    try:
        import glob as _g
        tot = 0
        for f in _g.glob(os.path.join(pkg_dir, "parameter", "*.gguf")):
            tot += os.path.getsize(f)
        return tot
    except Exception:
        return 0


def _loom_instances():
    """列出本机 loom-serve 进程：[(pid, cmdline)]。用于区分"我们自己的"和"别人的"实例。"""
    try:
        ps = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-CimInstance Win32_Process -Filter \"Name='loom-serve.exe'\" | "
             "Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress"],
            capture_output=True, timeout=15, creationflags=0x08000000)
        txt = (ps.stdout or b"").decode("utf-8", "replace").strip()
        if not txt:
            return []
        data = json.loads(txt)
        if isinstance(data, dict):
            data = [data]
        return [(int(d.get("ProcessId") or 0), str(d.get("CommandLine") or "")) for d in data]
    except Exception:
        return []


def _loom_instances_summary(my_port):
    """列出本机所有 loom-serve 实例（pid/监听端口/是否主实例），供 UI 展示重复实例。"""
    out = []
    try:
        for pid, cmd in _loom_instances():
            port = ""
            for tok in (cmd or "").split():
                if tok.startswith("--listen="):
                    port = tok.split("=", 1)[1]
                    break
            out.append({"pid": pid, "listen": port, "main": (":%d" % my_port) in (cmd or "")})
    except Exception:
        pass
    return out


def _serve_memory_guard(pkg_dir, force=False):
    """加载前检查：只对"别人的" loom-serve 实例（不是我们自己的、也不是即将被替换的那个）告警。"""
    try:
        import ctypes

        class _MS(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

        ms = _MS(); ms.dwLength = ctypes.sizeof(_MS)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms))
        avail = ms.ullAvailPhys / (1024 ** 3)
        need = _pkg_weights_bytes(pkg_dir) / (1024 ** 3)
        cfg = load_config()
        my_port = int(cfg.get("serve_port") or 18080)
        my_pid = int(SERVE.get("pid") or 0)
        # 实例枚举双通道：tasklist（一定列全）+ CIM（带命令行，便于展示模型路径）
        pids = set()
        try:
            r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq loom-serve.exe", "/FO", "CSV", "/NH"],
                               capture_output=True, timeout=10, creationflags=0x08000000)
            for ln in (r.stdout or b"").decode("utf-8", "replace").splitlines():
                parts = ln.split('","')
                if len(parts) >= 2:
                    try:
                        pids.add(int(parts[1].strip('"')))
                    except Exception:
                        pass
        except Exception:
            pass
        inst = _loom_instances()
        pids |= {p for p, _ in inst if p}
        own = set()
        if my_pid:
            own.add(my_pid)
        try:
            own |= set(_port_pids(my_port))
        except Exception:
            pass
        foreign = [(p, dict(inst).get(p, "")) for p in pids if p not in own]
        try:
            lp = Path(__file__).resolve().parent / "logs" / "guard.log"
            lp.parent.mkdir(parents=True, exist_ok=True)
            with open(lp, "a", encoding="utf-8") as f:
                f.write("[%s] need=%.1f avail=%.1f pid=%s port=%s inst=%s foreign=%s force=%s\n"
                        % (time.strftime("%H:%M:%S"), need, avail, my_pid, my_port,
                           [p for p, _ in inst], [p for p, _ in foreign], force))
        except Exception:
            pass
        if need <= 0:
            return None
        if foreign and not force:
            lst = "；".join("pid %d" % p for p, _ in foreign[:3])
            return ("检测到另外 %d 个 loom-serve 在运行：%s。两个 37 GB 级模型同时驻留会超出物理内存、"
                    "权重被换页，实测吞吐会从 ~73 t/s 掉到 ~50 t/s。建议先卸载它；"
                    "确需同时加载请再次确认。(可用内存 %.1f GB / 本包需要 %.1f GB)"
                    % (len(foreign), lst, avail, need))
        if need > avail * 0.85 and not force:
            return ("本包权重 %.1f GB，但当前可用物理内存只有 %.1f GB。加载后会换页到磁盘，吞吐会大幅下降；"
                    "建议先卸载其他模型或关闭占用内存的程序。(force 可强制加载)" % (need, avail))
        return None
    except Exception as e:
        try:
            lp = Path(__file__).resolve().parent / "logs" / "guard.log"
            with open(lp, "a", encoding="utf-8") as f:
                f.write("[%s] guard exception: %r\n" % (time.strftime("%H:%M:%S"), e))
        except Exception:
            pass
        return None


def serve_start(pkg_path, device=None, pkgs=None, engine=None, force=False):
    """启动 loom-serve。pkg_path 可为 None（空启动，之后 HTTP 注册）；pkgs 为多模型列表。"""
    pkgs = [p for p in (pkgs or ([pkg_path] if pkg_path else [])) if p] or None
    if pkgs and not pkg_path and len(pkgs) == 1:
        # 前端单模型也走 {packages:[...]}：规范化为单模型路径，才能带 --model/--preset
        pkg_path = pkgs[0]
    cfg = load_config()
    engine = (engine or cfg.get("default_engine") or "loom").lower()
    device = (device or "").strip()
    if "://" not in device:
        device = str(cfg.get("device") or DEFAULT_DEVICE)
    # 兼容旧配置：仍是 rdna://0 时自动迁移到 amdgpu spin 设备（实测 +10~30% 吞吐）
    if device == "rdna://0":
        device = DEFAULT_DEVICE
        try:
            cfg.setdefault("device", DEFAULT_DEVICE)
            _c = dict(cfg)
            _c["device"] = DEFAULT_DEVICE
            save_config(_c)
        except Exception:
            pass
    port = int(cfg["serve_port"])
    with SERVE_LOCK:
        SERVE["engine"] = engine
    try:
        _sc = cfg.get("serve", {}) or {}
        _stab = bool(_sc.get("stability_mode"))
        _spec = bool(cfg.get("speculative"))
        if (engine or "loom") == "loom" and pkg_path and _stab:
            # 默认按模型卡里的 preset 走（保留 MTP 投机解码，实测 73 t/s）；
            # 只有显式开启「稳定模式」或崩溃自动降级时才做 draft=0 的影子包。
            _stab_ctx = int((_sc.get("stability_ctx") or 131072))
            pkg_path = _stability_shadow(pkg_path, ctx=_stab_ctx, prefill=512)
    except Exception as e:
        log("[stability] 应用失败: %s" % e)
    if engine != "llama" and pkg_path:
        try:
            _warn = _serve_memory_guard(pkg_path, force=force)
            log("[guard] warn=%r inst=%s need=%.1fGB" % (_warn, _loom_instances(), _pkg_weights_bytes(pkg_path)/(1024**3)))
            if _warn:
                return {"ok": False, "error": _warn, "can_force": True}
        except Exception:
            pass
    if engine == "llama":
        if not engines.llama_ok(cfg.get("llama_server") or ""):
            return {"ok": False, "error": "本机还没有 llama-server 引擎，请到「设置 → 引擎」下载，"
                                          "或等待首次启动时的自动安装完成"}
        return _serve_start_llama(pkg_path, port)
    if not engines.loom_ok(cfg.get("loom_dir") or ""):
        return {"ok": False, "error": "本机还没有 Loom 运行时（loom-serve.exe），请到「设置 → 引擎」下载"
                                      "（应用内会自动从 PyPI 取官方发行版，不依赖 Lemonade）"}
    try:
        cur_st = serve_status()
        cur = [str(x).lower().replace("/", "\\") for x in (cur_st.get("pkgs") or ([cur_st.get("pkg")] if cur_st.get("pkg") else []))]
        want = [str(x).lower().replace("/", "\\") for x in (pkgs or [])]
        if cur_st.get("phase") == "running" and want and cur and cur != want:
            serve_stop()
    except Exception as e:
        log("serve_start 切换前探测失败: %s" % e)
    with SERVE_LOCK:
        if SERVE["proc"] is not None and SERVE["proc"].poll() is None:
            # 已在运行：请求的模型集合与当前不同则先停后启（切换模型/多模型切换）
            cur = [str(x).lower() for x in (SERVE.get("pkgs") or ([SERVE["pkg"]] if SERVE.get("pkg") else []))]
            want = [str(x).lower() for x in (pkgs or [])]
            if want and cur != want:
                pass  # 落到下面 serve_stop 后再启动
            else:
                # 已经是同一个模型集合：幂等返回（避免用户点“加载”时看到误报错误）
                return {"ok": True, "phase": "running", "port": SERVE.get("port"), "pkg": SERVE.get("pkg"), "note": "already-loaded"}
        if pkg_path and not (Path(pkg_path) / "model.json").is_file():
            return {"ok": False, "error": f"不是 Loom 模型包（缺 model.json）: {pkg_path}"}
        if port_in_use(port):
            # 端口被占用：若占用者是残留的 loom-serve（管理器重启后孤儿进程），清理后继续
            pids = _port_pids(port)
            stale = [pid for pid in pids if "loom-serve" in _pid_image(pid)]
            for pid in stale:
                _kill_pid(pid)
            if stale:
                time.sleep(1.5)
            if port_in_use(port):
                return {"ok": False, "error": f"端口 {port} 已被占用（pid {pids or '未知'}）"}
        log_file = LOGS / f"loom-serve-{time.strftime('%Y%m%d-%H%M%S')}.log"
        args = [exe("loom-serve.exe"), f"--device={device}", f"--listen=127.0.0.1:{port}"]
        mem_gb = _memory_budget_gb()
        if mem_gb:
            args.append("--memory_bytes=%d" % int(mem_gb * 1024 ** 3))
        if pkgs and len(pkgs) > 1:
            # 多模型时 loom-serve 不允许 --preset（只对单模型有效）；包内只有一个 preset 时自动选择
            for _p in pkgs:
                args.append("--model=%s" % _p)
        elif pkg_path:
            # 官方包有多个 presets（source / r9700），loom-serve 必须显式选择
            preset = None
            try:
                mj = json.loads((Path(pkg_path) / "model.json").read_text("utf-8"))
                if not isinstance(mj.get("services"), dict):
                    return {"ok": False, "error": "model.json 缺少顶层 services/presets（旧版生成器产物），请在「算子工作台」重新生成该包"}
                presets = mj.get("presets") or {}
                if isinstance(presets, dict) and presets:
                    preset = "chat" if "chat" in presets else sorted(presets)[0]
            except Exception:
                preset = None
            args.append(f"--model={pkg_path}")
            if preset:
                args.append(f"--preset={preset}")
        env = dict(os.environ)
        env["PF_DISABLE_COLOR"] = "1"
        try:
            ref = open(log_file, "w", encoding="utf-8", errors="replace")
            proc = subprocess.Popen(
                args,
                cwd=str(loom_dir()),
                stdout=ref,
                stderr=subprocess.STDOUT,
                env=env,
                # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP：独立于管理器控制台，
                # 不弹 cmd 窗口，关闭任何控制台都不会连带停掉 loom-serve
                creationflags=0x00000008 | 0x00000200,
            )
            ref.close()
        except Exception as e:
            return {"ok": False, "error": f"启动失败: {e}"}
        SERVE.update(
            {"proc": proc, "port": port, "device": device, "pkg": pkg_path, "pkgs": pkgs,
             "name": Path(pkg_path).name if pkg_path else None,
             "started_at": time.time(), "log_file": str(log_file)}
        )
    # 等健康 + 等注册/准备结果（loom-serve 的注册是异步的）
    deadline = time.time() + 90
    while time.time() < deadline:
        with SERVE_LOCK:
            p = SERVE["proc"]
            dead = p is None or p.poll() is not None
        if dead:
            st = serve_status()
            tail = (st.get("log_tail") or "")[-4000:]
            with SERVE_LOCK:
                SERVE["error"] = "loom-serve 启动后退出"
            return {"ok": False, "error": "loom-serve 已退出，详见日志", "log_tail": tail}
        try:
            code, _ = http_get(f"http://127.0.0.1:{port}/healthz", timeout=2)
            if code == 200:
                st = _probe_status(port, ttl=0.5)
                models = (st or {}).get("models") or []
                reg_err = next((m.get("error") for m in models if m.get("error")), None)
                if reg_err:
                    with SERVE_LOCK:
                        SERVE["error"] = "模型注册失败：" + str(reg_err)
                    serve_stop()
                    return {"ok": False, "error": "模型注册失败：" + str(reg_err)}
                ready_ids = [m for m in models if (m.get("registration") or "") == "ready"]
                if ready_ids:
                    with SERVE_LOCK:
                        SERVE["error"] = None
                        try:
                            SERVE["context"] = int(ready_ids[0].get("context_length") or 0)
                        except Exception as e:
                            log("serve_start 读取 context_length 失败: %s" % e)
                    return {"ok": True, "phase": "running", "port": port, "pkg": pkg_path}
                try:
                    rc, _ = http_get(f"http://127.0.0.1:{port}/ready", timeout=1)
                    if rc == 200:
                        with SERVE_LOCK:
                            SERVE["error"] = None
                        return {"ok": True, "phase": "running", "port": port, "pkg": pkg_path}
                except Exception:
                    pass
        except Exception:
            pass
        time.sleep(0.8)
    # 超时：给出池预算提示并清理进程，避免用户卡在“加载中”
    st = _probe_status(port, ttl=0.1)
    limit = (st or {}).get("pool_limit_bytes")
    hi = _hardware_info()
    msg = "模型准备超时（90s）：loom-serve 未报告可用模型"
    if limit:
        msg = ("模型参数超过弹性内存池预算（%.1f GB，本机系统内存 %.1f GB）。"
               "显存 %.1f GB 为共享显存上限，loom-serve 弹性池按系统内存计，需换更小的量化/模型。"
               % (limit / 1024 ** 3, hi.get("mem_total_gb") or 0, hi.get("vram_total_gb") or 0))
    with SERVE_LOCK:
        SERVE["error"] = msg
    serve_stop()
    return {"ok": False, "error": msg, "log_tail": serve_log_tail(3000)}


def _register_on_start(pkg_path):
    """--model 方式已注册；空启动时无需额外动作。"""
    return


def serve_unload(model):
    """卸载单个模型；只剩一个模型时退化为整体停止。"""
    st = serve_status()
    if st.get("phase") != "running":
        return {"ok": False, "error": "引擎未运行"}
    models = st.get("models") or []
    names = [m.get("id") for m in models]
    if model not in names:
        return {"ok": False, "error": f"模型 {model} 未加载"}
    if len(names) <= 1:
        return serve_stop()
    port = int(load_config()["serve_port"])
    try:
        import urllib.request
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/models/unregister",
            data=json.dumps({"model": model}).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            code = resp.status
            data = resp.read().decode("utf-8", "replace")
    except Exception as e:
        return {"ok": False, "error": f"unregister 失败：{e}"}
    if code not in (200, 202):
        return {"ok": False, "error": str(data)[:300]}
    with SERVE_LOCK:
        SERVE["models"] = [m for m in models if m.get("id") != model]
    return {"ok": True, "data": {"unloaded": model, "models": [m.get("id") for m in SERVE["models"]]}}



def _is_embedding_pkg(pkg_path):
    """判断包是否为 embedding 模型：目录名/模型名含 embed，或 services 声明 kind=embedding。"""
    try:
        name = Path(pkg_path).name.lower()
        if "embed" in name:
            return True
        mj = Path(pkg_path) / "model.json"
        if mj.is_file():
            m = json.loads(mj.read_text("utf-8"))
            for svc in (m.get("services") or {}).values():
                if str(svc.get("kind") or "").lower() == "embedding":
                    return True
            mid = str((m.get("model") or {}).get("id") or "").lower()
            if "embed" in mid:
                return True
    except Exception:
        pass
    return False


def _serve_start_llama(pkg_path, port):
    """用 llama-server 启动单个模型包（llama.cpp 后端，性能约为 loom 的一半）。"""
    if not pkg_path:
        return {"ok": False, "error": "llama 引擎需要指定模型包"}
    exe_path = llama_server_exe()
    if not exe_path:
        return {"ok": False, "error": "未找到 llama-server.exe：请在设置里填写 llama_server 路径"}
    pkg = Path(pkg_path)
    gguf = ""
    try:
        cands = [f for f in (pkg / "parameter").glob("*.gguf")
                 if "mmproj" not in f.name.lower() and not f.name.lower().startswith(("mtp-", "nextn-"))
                 and not re.search(r"dflash|draft", f.name, re.I)]
        if cands:
            cands.sort(key=lambda f: -f.stat().st_size)
            gguf = str(cands[0])
    except Exception:
        pass
    if not gguf:
        return {"ok": False, "error": "包里没有主权重 GGUF"}
    ctx = _pkg_ctx(pkg)
    name = pkg.name
    with SERVE_LOCK:
        if SERVE["proc"] is not None and SERVE["proc"].poll() is None:
            return {"ok": False, "error": "服务已在运行（pid %d）" % SERVE["proc"].pid}
        if port_in_use(port):
            pids = _port_pids(port)
            for pid in pids:
                if any(k in _pid_image(pid).lower() for k in ("loom-serve", "llama-server")):
                    _kill_pid(pid)
            if port_in_use(port):
                return {"ok": False, "error": f"端口 {port} 已被占用（pid {pids or '未知'}）"}
        log_file = LOGS / f"llama-server-{time.strftime('%Y%m%d-%H%M%S')}.log"
        args = [exe_path, "-m", gguf, "-c", str(ctx), "--host", "127.0.0.1",
                "--port", str(port), "-ngl", "999", "--alias", name, "--parallel", "1"]
        if _is_embedding_pkg(pkg):
            args += ["--embedding", "--pooling", "last", "--embd-normalize", "2"]
        env = dict(os.environ)
        try:
            ref = open(log_file, "w", encoding="utf-8", errors="replace")
            proc = subprocess.Popen(args, cwd=str(pkg), stdout=ref, stderr=subprocess.STDOUT,
                                    env=env, creationflags=0x00000008 | 0x00000200)
            ref.close()
        except Exception as e:
            return {"ok": False, "error": f"启动 llama-server 失败: {e}"}
        SERVE.update({"proc": proc, "port": port, "device": "llama",
                      "pkg": str(pkg), "pkgs": [str(pkg)], "name": name,
                      "started_at": time.time(), "log_file": str(log_file), "engine": "llama"})
    deadline = time.time() + 120
    while time.time() < deadline:
        with SERVE_LOCK:
            p = SERVE["proc"]
            dead = p is None or p.poll() is not None
        if dead:
            tail = ""
            try:
                tail = Path(str(SERVE.get("log_file") or "")).read_text("utf-8", "replace")[-3000:]
            except Exception:
                pass
            with SERVE_LOCK:
                SERVE["error"] = "llama-server 启动后退出"
            return {"ok": False, "error": "llama-server 已退出", "log_tail": tail}
        try:
            code, body = http_get(f"http://127.0.0.1:{port}/health", timeout=2)
            if code == 200:
                with SERVE_LOCK:
                    SERVE["engine"] = "llama"
                return {"ok": True, "phase": "running", "port": port, "pkg": str(pkg), "engine": "llama"}
        except Exception:
            pass
        time.sleep(0.5)
    return {"ok": False, "error": "llama-server 启动超时（120s）"}

def serve_stop():
    """停止引擎；任何内部异常都回退为按端口清理，避免上层拿到 500。"""
    try:
        return _serve_stop_impl()
    except Exception as e:
        log("[serve_stop] 内部异常，回退按端口清理: %s" % repr(e))
        try:
            port = int(load_config().get("serve_port") or 18080)
            stopped = []
            for pid in _port_pids(port):
                img = _pid_image(pid)
                if img and (("loom-serve" in img) or ("llama-server" in img)):
                    _kill_pid(pid)
                    stopped.append(pid)
            with SERVE_LOCK:
                SERVE["proc"] = None
                SERVE["started_at"] = None
            return {"ok": True, "note": "已回退清理", "stopped": stopped}
        except Exception as e2:
            return {"ok": False, "error": "停止失败: %s / %s" % (e, e2)}


def _llama_status():
    """llama-server 的状态探测（/health + /v1/models）。"""
    port = int(load_config().get("serve_port") or 18080)
    out = {"phase": "stopped", "pid": None, "port": port, "pkg": None, "models": [],
           "engine": "llama", "device": "llama", "error": None, "started_at": None}
    with SERVE_LOCK:
        proc = SERVE.get("proc")
        out["pid"] = proc.pid if proc is not None else None
        out["pkg"] = SERVE.get("pkg")
        out["started_at"] = SERVE.get("started_at")
        out["error"] = SERVE.get("error")
        if proc is not None and proc.poll() is None:
            out["phase"] = "running"
    try:
        code, _ = http_get(f"http://127.0.0.1:{port}/health", timeout=2)
        if code == 200:
            code2, body2 = http_get(f"http://127.0.0.1:{port}/v1/models", timeout=3)
            if code2 == 200:
                data = json.loads(body2 or "{}")
                out["models"] = [{"id": m.get("id"), "registration": "ready"} for m in (data.get("data") or [])]
    except Exception:
        pass
    if out["phase"] == "running" and not out["models"]:
        out["phase"] = "loading"
    return out


def _serve_stop_impl():
    with SERVE_LOCK:
        p = SERVE["proc"]
        if p is None or p.poll() is not None:
            SERVE["proc"] = None
            # 接管外部遗留的 loom-serve：按端口找进程
            cfg = load_config()
            stopped = []
            port = int(cfg["serve_port"])
            for pid in _port_pids(port):
                img = _pid_image(pid)
                if img and "loom-serve" not in img:
                    continue  # 不是引擎（例如用户自己占用了端口），不误杀
                _kill_pid(pid)
                stopped.append(pid)
            deadline = time.time() + 3
            while time.time() < deadline and port_in_use(port):
                time.sleep(0.2)
            SERVE["proc"] = None
            SERVE["started_at"] = None
            return {"ok": True, "note": "未在运行", "adopted_stopped": stopped}
        try:
            p.send_signal(subprocess.signal.CTRL_BREAK_EVENT)
        except Exception:
            pass
        deadline = time.time() + 4
        while time.time() < deadline and p.poll() is None:
            time.sleep(0.3)
        if p.poll() is None:
            try:
                p.terminate()
            except Exception:
                pass
            deadline = time.time() + 5
            while time.time() < deadline and p.poll() is None:
                time.sleep(0.3)
        if p.poll() is None:
            p.kill()
            p.wait()
        SERVE["proc"] = None
        SERVE["started_at"] = None
        SERVE["error"] = None
    _rotate_logs()
    return {"ok": True}


def serve_registration_failed(status=None):
    """返回第一个注册失败的模型条目（None 表示健康）。"""
    st = status
    if st is None:
        try:
            st = _probe_status(int(load_config()["serve_port"]), ttl=2.0) or {}
        except Exception:
            st = {}
    for m in st.get("models") or []:
        reg = m.get("registration")
        if reg and reg not in ("ready", "preparing"):
            return m
    return None


def recover_serve(force=False):
    """GPU 驱动瞬时错误（DATA_LOSS）导致模型注册失败时自动恢复引擎。
    仅当存在上次加载的模型包、且不在冷却期内才执行；返回是否执行了重启。"""
    cfg = load_config()
    sc = cfg.get("serve", {}) or {}
    if not sc.get("auto_recover", True) and not force:
        return False
    cooldown = float(sc.get("auto_recover_cooldown", 90) or 0)
    now = time.time()
    with SERVE_LOCK:
        pkg = SERVE.get("pkg")
        if not pkg:
            try:
                pkg = serve_status().get("pkg")
            except Exception:
                pkg = None
        if not pkg:
            return False
        if SERVE.get("recovering"):
            return False
        if not force and now - float(SERVE.get("last_recover") or 0) < cooldown:
            return False
        SERVE["recovering"] = True
        SERVE["last_recover"] = now
        device = SERVE.get("device")
    try:
        log("[auto-recover] 引擎模型不可用，自动重启：%s" % pkg)
        serve_stop()
        r = serve_start(pkg, device, engine=SERVE.get("engine"))
        log("[auto-recover] 重启结果：%s" % ("ok" if r.get("ok") else r.get("error")))
        if r.get("ok"):
            with SERVE_LOCK:
                SERVE["recover_fail"] = 0
        return bool(r.get("ok"))
    except Exception as e:
        import traceback
        log("[auto-recover] 失败：%s" % e)
        log(traceback.format_exc()[-800:])
        try:
            with SERVE_LOCK:
                n = int(SERVE.get("recover_fail") or 0) + 1
                SERVE["recover_fail"] = n
            if n >= 2:
                cf = load_config()
                sv = cf.setdefault("serve", {})
                if not sv.get("stability_mode"):
                    sv["stability_mode"] = True
                    save_config(cf)
                    log("[auto-recover] 连续失败 %d 次，已开启稳定模式（ctx=32K/prefill=512/无投机）" % n)
        except Exception:
            pass
        return False
    finally:
        with SERVE_LOCK:
            SERVE["recovering"] = False


def _autoheal_loop():
    """后台每 15s 巡检：模型注册失败且无人在恢复时，自动重启引擎一次。"""
    while True:
        try:
            time.sleep(15)
            cfg = load_config()
            if not (cfg.get("serve", {}) or {}).get("auto_recover", True):
                continue
            st = serve_status()
            if st.get("phase") != "running":
                continue
            bad = serve_registration_failed((st.get("models") and {"models": st["models"]}) or None)
            if bad and bad.get("error"):
                recover_serve()
        except Exception as e:
            log("_autoheal_loop 异常: %s" % e)


DATA_LOSS_MARK = "DATA_LOSS"


def serve_data_loss():
    """最近一次 serve 日志里是否有 GPU 驱动 DATA_LOSS。"""
    try:
        t = serve_log_tail(80) or ""
        return DATA_LOSS_MARK in t or "kernel_queue_refresh_status" in t
    except Exception:
        return False


def serve_log_tail(n=300):
    return _tail(SERVE["log_file"], n) if SERVE["log_file"] else ""


# ------------------------------------------------------------------ loom http
def loom_get(path, timeout=5):
    """GET loom-serve 端点，返回 (code, parsed json|text)。"""
    port = int(load_config()["serve_port"])
    try:
        code, body = http_get(f"http://127.0.0.1:{port}{path}", timeout=timeout)
        txt = body.decode("utf-8", "replace")
        try:
            return code, json.loads(txt)
        except Exception:
            return code, txt
    except Exception as e:
        return 0, {"error": str(e)}


# ------------------------------------------------------------------ handlers
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "LoomConsole/1.0"

    # ---- low-level
    def _send(self, code, obj=None, raw=None, ctype="application/json; charset=utf-8"):
        if raw is not None:
            data = raw
        elif obj is not None:
            data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        else:
            data = b""
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if data:
            self.wfile.write(data)

    def _json(self, obj, code=200):
        self._send(code, obj)

    def _err(self, code, msg):
        self._json({"ok": False, "error": msg}, code)

    def _body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0:
                return {}
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception as e:
            log("_body 解析失败（Content-Length=%s）: %s" % (n, e))
            return {}

    def log_message(self, fmt, *args):
        pass  # 静默

    # ---- GET
    def do_GET(self):
        u = urlparse(self.path)
        p = u.path
        q = parse_qs(u.query)
        try:
            if p == "/" or p == "/index.html":
                return self._serve_static("index.html")
            if p.startswith("/static/"):
                return self._serve_static(p[len("/static/"):])
            if p == "/api/packages":
                return self._json({"ok": True, "data": scan_packages(force=q.get("force", ["0"])[0] == "1")})
            if p == "/v1/models":
                return self._oai_models()
            if p == "/api/debug/threads":
                import sys as _sys, traceback as _tb
                frames = _sys._current_frames()
                out = []
                for tid, fr in frames.items():
                    out.append("--- thread %s ---\n%s" % (tid, "".join(_tb.format_stack(fr))))
                return self._json({"ok": True, "data": out})
            if p == "/api/serve/status":
                _st = serve_status()
                try:
                    if serve_data_loss():
                        _st["data_loss"] = True
                        if not _st.get("error"):
                            _st["error"] = ("GPU 驱动故障（DATA_LOSS / kernel_queue_refresh_status）："
                                            "引擎被驱动复位。已尝试自动降配重启；若反复出现请开启「稳定模式」"
                                            "（上下文 32K、无投机解码），或改用 llama 引擎。")
                except Exception:
                    pass
                return self._json({"ok": True, "data": _st})
            if p == "/api/serve/log":
                n = int(q.get("n", ["300"])[0])
                return self._json({"ok": True, "data": serve_log_tail(n)})
            if p == "/api/loom/status":
                code, data = loom_get("/v1/status")
                return self._json({"ok": code == 200, "code": code, "data": data})
            if p == "/api/loom/models":
                code, data = loom_get("/v1/models")
                return self._json({"ok": code == 200, "code": code, "data": data})
            if p == "/api/loom/metrics":
                code, data = loom_get("/metrics")
                return self._json({"ok": code == 200, "code": code, "data": data})
            if p == "/api/devices":
                return self._json(self._devices())
            if p == "/api/components":
                return self._json({"ok": True, "data": components_status()})
            if p == "/api/engines":
                cfg0 = load_config()
                return self._json({"ok": True, "data": {
                    "dir": cfg0.get("engine_dir") or str(ENGINES_DIR),
                    "engines": engines.status(cfg0.get("engine_dir") or str(ENGINES_DIR),
                                              cfg0.get("loom_dir") or "",
                                              cfg0.get("llama_server") or ""),
                    "progress": engines.progress(),
                }})
            if p == "/api/version":
                return self._json(self._version())
            if p == "/api/config":
                return self._json({"ok": True, "data": load_config()})
            if p == "/api/engine/dashboard":
                return self._json(engine_dashboard())
            if p == "/api/serve/metrics":
                self._json(serve_metrics())
                return
            if p == "/api/metrics":
                return self._json(self._metrics())
            if p == "/api/api-info":
                return self._json(self._api_info())
            if p == "/api/kernels":
                return self._json(self._kernels_list())
            if p == "/api/kernels/file":
                return self._json(self._kernels_read(q.get("path", [""])[0]))
            if p == "/api/kernels/samples":
                return self._json(self._kernels_samples())
            if p == "/api/kernels/templates":
                return self._json(self._kernels_templates())
            if p == "/api/kernels/copy_sample":
                return self._json(self._kernels_copy_sample(q))
            if p == "/api/models/templates":
                return self._json(self._models_templates())
            if p == "/api/models/inspect":
                return self._json(self._models_inspect(q.get("path", [""])[0]))
            if p == "/api/models/gguf-files":
                return self._json(self._gguf_files())
            if p == "/api/repos/search":
                return self._json(
                    self._repos_search(q.get("repo", ["hf"])[0], q.get("q", [""])[0])
                )
            if p == "/api/repos/files":
                return self._json(
                    self._repos_files(q.get("repo", ["hf"])[0], q.get("name", [""])[0])
                )
            if p == "/api/models/download/reset":
                with DL_LOCK:
                    DL_STATE.update({"active": False, "done": False, "error": None,
                                     "pkg": None, "speed": 0.0, "got": 0, "total": 0})
                return self._json({"ok": True})
            if p == "/api/models/download/progress":
                with DL_LOCK:
                    return self._json({"ok": True, "data": dict(DL_STATE)})
            self._err(404, "not found")
        except Exception as e:
            self._err(500, str(e))

    # ---- POST
    def do_POST(self):
        p = urlparse(self.path).path
        try:
            body = self._body()
            if p == "/api/serve/start":
                pkgs = body.get("packages") or None
                pkg = body.get("package") or None
                if pkgs:
                    try:
                        serve_stop()
                    except Exception:
                        pass
                    return self._json(serve_start(None, body.get("device"), pkgs=pkgs,
                                                  engine=body.get("engine") or None,
                                                  force=bool(body.get("force"))))
                return self._json(serve_start(pkg, body.get("device"), engine=body.get("engine") or None,
                                             force=bool(body.get("force"))))
            if p == "/api/engines/install":
                which = str((body or {}).get("which") or "").strip().lower()
                if which not in ("loom", "llama"):
                    return self._err(400, "which 必须是 loom 或 llama")
                cfg0 = load_config()
                root = cfg0.get("engine_dir") or str(ENGINES_DIR)

                def _run_install():
                    r = engines.install(which, root, log=log)
                    if r.get("ok"):
                        c = load_config()
                        if which == "loom":
                            c["loom_dir"] = r.get("dir")
                        else:
                            c["llama_server"] = r.get("path")
                        save_config(c)
                    log("[engines] install %s -> %s" % (which, r))

                threading.Thread(target=_run_install, daemon=True).start()
                return self._json({"ok": True, "data": {"which": which, "started": True}})
            if p == "/api/components/upgrade":
                return self._json(component_upgrade(body.get("component") or ""))
            if p == "/api/serve/stop":
                return self._json(serve_stop())
            if p == "/api/serve/unload":
                return self._json(serve_unload(body.get("model") or ""))
            if p == "/api/serve/restart":
                pkg = SERVE.get("pkg")
                if not pkg:
                    st = serve_status()
                    pkg = st.get("pkg")
                serve_stop()
                return self._json(serve_start(pkg, body.get("device"), force=bool(body.get("force"))))
            if p == "/api/loom/register":
                return self._json(self._loom_register(body))
            if p == "/api/chat":
                return self._chat_proxy(body)
            if p == "/v1/embeddings":
                return self._oai_embeddings(body)
            if p == "/v1/chat/completions":
                return self._oai_chat(body)
            if p == "/api/kernels/save":
                return self._json(self._kernels_save(body))
            if p == "/api/kernels/compile":
                return self._json(self._kernels_compile(body))
            if p == "/api/kernels/check":
                return self._json(self._kernels_check(body))
            if p == "/api/kernels/run":
                return self._json(self._kernels_run(body))
            if p == "/api/models/generate":
                return self._json(self._models_generate(body))
            if p == "/api/models/import":
                return self._json(self._models_import(body))
            if p == "/api/models/delete":
                return self._json(models_delete(body.get("path")))
            if p == "/api/models/unhide":
                return self._json(models_unhide(body.get("path")))
            if p == "/api/models/download":
                return self._json(self._models_download(body))
            if p == "/api/config":
                return self._json(self._save_cfg(body))
            if p == "/api/manager/shutdown":
                self._json({"ok": True})
                threading.Thread(target=self._shutdown_all, daemon=True).start()
                return
            self._err(404, "not found")
        except Exception as e:
            self._err(500, str(e))

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Allow", "GET,POST,OPTIONS")
        self.send_header("Content-Length", "0")
        self.end_headers()

    # ---- static
    def _serve_static(self, rel):
        target = (WEB / rel).resolve()
        try:
            target.relative_to(WEB.resolve())
        except ValueError:
            return self._err(403, "forbidden")
        if not target.is_file():
            return self._err(404, "not found")
        ctype = {
            ".html": "text/html; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".svg": "image/svg+xml",
            ".png": "image/png",
            ".ico": "image/x-icon",
            ".json": "application/json; charset=utf-8",
        }.get(target.suffix.lower(), "application/octet-stream")
        raw = target.read_bytes()
        self._send(200, raw=raw, ctype=ctype)

    # ---- devices / version
    def _devices(self):
        out = {"ok": True, "data": []}
        try:
            code, so, se = run_capture([exe("amdf-info.exe")], timeout=15)
            devices = []
            for line in (so or "").splitlines():
                line = line.strip()
                m = re.match(r"(rdna|gfx|x86|xdna|cpu|cuda|hip)://(\d+)\s+(.*)$", line)
                if m:
                    devices.append({"uri": f"{m.group(1)}://{m.group(2)}", "desc": m.group(3)})
            out["data"] = devices or [{"uri": "rdna://0", "desc": "(amdf-info 未解析)"}]
            out["raw"] = (so or "")[:2000]
        except Exception as e:
            out["data"] = [{"uri": "rdna://0", "desc": str(e)}]
        hi = _hardware_info()
        for k, v in hi.items():
            if v:
                out[k] = v
        return out


    def _metrics_enrich(self, d):
        try:
            hi = _hardware_info()
            d["vram_total_mb"] = int((hi.get("vram_total_gb") or 0) * 1024)
            d["gpu_shared_gb"] = hi.get("gpu_shared_gb") or 0
            d["gpu_name"] = hi.get("gpu_name") or ""
            d["npu"] = hi.get("npu") or ""
            d["mem_total_mb"] = d.get("mem_total_mb") or int((hi.get("mem_total_gb") or 0) * 1024)
            tot = d.get("mem_total_mb")
            for k in ("gpu_dedicated_mb", "gpu_shared_mb"):
                v = d.get(k)
                if tot and v is not None and v > tot * 2:
                    d[k] = None
            if d.get("cpu_util") is None:
                d["cpu_util"] = d.get("cpu")
            try:
                tot0 = d.get("mem_total_mb"); avail0 = d.get("mem_avail_mb")
                if d.get("mem_percent") is None and tot0 and avail0 is not None:
                    d["mem_percent"] = round((tot0 - avail0) / tot0 * 100, 1)
            except Exception:
                pass
            used = (d.get("gpu_dedicated_mb") or 0) + (d.get("gpu_shared_mb") or 0)
            d["vram_used_mb"] = used or None
            try:
                d["pool_limit_gb"] = round(
                    (_probe_status(int(load_config()["serve_port"]), ttl=3.0) or {}).get("pool_limit_bytes", 0) / 1024 ** 3, 1
                ) or None
            except Exception:
                pass
        except Exception:
            pass
        return {"ok": True, "data": d}

    def _api_info(self):
        st = serve_status()
        port = int(load_config()["serve_port"])
        models = st.get("models") or []
        model_id = models[0].get("id") if models else (Path(st["pkg"]).name if st.get("pkg") else "（未加载）")
        ctx = models[0].get("context_length") if models else None
        max_out = models[0].get("max_output_tokens") if models else None
        pool = st.get("pool_limit_bytes")
        mport = int(load_config().get("manager_port") or 8788)
        return {"ok": True, "data": {
            "base_url": f"http://127.0.0.1:{mport}/v1",
            "chat_url": f"http://127.0.0.1:{mport}/v1/chat/completions",
            "models_url": f"http://127.0.0.1:{mport}/v1/models",
            "raw_base_url": f"http://127.0.0.1:{port}/v1",
            "raw_chat_url": f"http://127.0.0.1:{port}/v1/chat/completions",
            "status_url": f"http://127.0.0.1:{port}/v1/status",
            "dashboard_url": f"http://127.0.0.1:{port}/dashboard/",
            "model": model_id or "（未加载）",
            "context_length": ctx,
            "max_output_tokens": max_out,
            "auth": None,
            "auth_note": "无需鉴权；/v1 兼容入口会自动按上下文裁剪 max_tokens 并给出中文错误，推荐客户端使用 8788 的 /v1",
            "pool_limit_gb": round(pool / 1024 ** 3, 1) if pool else None,
            "phase": st.get("phase"),
            "error": st.get("error"),
        }}

    def _version(self):
        try:
            code, so, se = run_capture([exe("loom-serve.exe"), "--version"], timeout=15)
            return {"ok": code == 0, "data": (so or se).strip(),
                    "app_version": APP_VERSION}
        except Exception as e:
            return {"ok": False, "data": str(e)}

    # ---- metrics
    def _metrics(self):
        # 优先读后台采集循环写出的快照（1s 一次，界面不再卡顿）
        try:
            if DIAG.exists() and time.time() - DIAG.stat().st_mtime < 6:
                d = json.loads(DIAG.read_text("utf-8-sig"))
                d["ok"] = True
                d["cached"] = True
                return self._metrics_enrich(d)
        except Exception:
            pass
        if not METRICS_PS1.exists():
            return {"ok": False, "error": "collect_metrics.ps1 不存在"}
        try:
            p = subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(METRICS_PS1)],
                capture_output=True,
                creationflags=NOWIN,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
            )
            d = json.loads(p.stdout or "{}")
            # 某些平台 dedicated usage 计数器异常（TB 级），超过物理内存 2 倍即视为无效
            try:
                tot = d.get("mem_total_mb")
                ded = d.get("gpu_dedicated_mb")
                if tot and ded is not None and ded > tot * 2:
                    d["gpu_dedicated_mb"] = None
            except Exception:
                pass
            return self._metrics_enrich(d)
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # ---- loom register (空服务注册模型)
    def _loom_register(self, body):
        pkg = body.get("path")
        name = body.get("name") or (Path(pkg).name if pkg else "")
        if not pkg or not (Path(pkg) / "model.json").is_file():
            return {"ok": False, "error": "无效包路径"}
        payload = json.dumps(
            {"name": name, "definition": str(Path(pkg) / "model.json")}, ensure_ascii=False
        ).encode("utf-8")
        port = int(load_config()["serve_port"])
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/v1/models/register",
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=10) as r:
                return {"ok": True, "code": r.status, "data": r.read().decode("utf-8", "replace")}
        except urllib.error.HTTPError as e:
            return {"ok": False, "code": e.code, "error": e.read().decode("utf-8", "replace")}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # ---- chat proxy (SSE)
    def _chat_payload(self, body):
        """按上下文护栏构造发往 loom-serve 的请求体。返回 (payload, error)。"""
        cfg = load_config()
        chat_cfg = cfg.get("chat", {})
        model_id = body.get("model") or SERVE.get("name")
        if not model_id:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{int(cfg['serve_port'])}/v1/models", timeout=5) as r:
                    lst = json.loads(r.read().decode("utf-8", "replace")).get("data") or []
                if lst:
                    model_id = lst[0].get("id")
            except Exception:
                model_id = None
        if not model_id and SERVE.get("pkg"):
            model_id = Path(SERVE["pkg"]).name
        # 客户端可能还带着旧模型名（例如换了大上下文包）：自动纠正为当前已加载模型
        try:
            _st2 = _probe_status(int(cfg["serve_port"]), ttl=2.0) or {}
            _ids = [m.get("id") for m in (_st2.get("models") or []) if m.get("id")]
            if _ids and model_id not in _ids:
                model_id = _ids[0]
        except Exception:
            pass
        payload = {
            "model": model_id or "default",
            "messages": body.get("messages") or [],
            "stream": body.get("stream", True),
        }
        for k in ("temperature", "top_p", "top_k", "max_tokens", "seed", "thinking", "reasoning_effort",
                  "response_format", "stop", "presence_penalty", "frequency_penalty", "repetition_penalty",
                  "min_p", "top_a", "logprobs", "top_logprobs", "stream_options"):
            if body.get(k) is not None:
                payload[k] = body[k]
        # 工具调用：Agent 客户端（DSH 等）会带 tools/tool_choice；不转发的话模型只能看到
        # "必须用工具"的提示却拿不到工具清单，会只思考不出正文（表现为空回合/退化）
        for k in ("tools", "tool_choice", "parallel_tool_calls"):
            if body.get(k) is not None:
                payload[k] = body[k]
        if payload.get("thinking") is None and body.get("thinking") is None:
            payload["thinking"] = bool(chat_cfg.get("thinking", True))
        if body.get("max_tokens") is None and chat_cfg.get("max_tokens") is not None:
            payload["max_tokens"] = chat_cfg["max_tokens"]
        for k in ("max_tokens", "seed", "top_k"):
            v = payload.get(k)
            if isinstance(v, int) and v < 0:
                payload.pop(k, None)
        ctx = int(SERVE.get("context") or 0)
        if not ctx:
            _st = _probe_status(int(cfg["serve_port"]), ttl=2.0) or {}
            _ms = _st.get("models") or []
            if _ms:
                ctx = int(_ms[0].get("context_length") or 0)
                with SERVE_LOCK:
                    SERVE["context"] = ctx
        msgs = payload.get("messages") or []
        est_in = sum(len(str(m.get("content") or "")) for m in msgs) // 2 + 16 * len(msgs) + 32
        mt = payload.get("max_tokens")
        # 单次生成上限 chat.max_tokens_cap（默认 32768；0 = 不额外限制，只受上下文剩余额度约束）
        try:
            mt_cap = int(load_config().get("chat", {}).get("max_tokens_cap", 32768))
        except Exception:
            mt_cap = 32768
        if mt_cap < 0:
            mt_cap = 32768
        if ctx:
            avail = ctx - est_in - 64
            if est_in >= ctx - 64:
                return None, ("输入超过模型上下文（%d tokens）。当前包上下文为 %d；"
                              "请缩短输入，或在设置中把「生成包上下文」调大后重新生成该模型包。"
                              % (ctx, ctx))
            want = mt if (isinstance(mt, int) and mt > 0) else (mt_cap if mt_cap > 0 else avail)
            lim = [want, avail] + ([mt_cap] if mt_cap > 0 else [])
            eff = max(64, min(lim))
            payload["max_tokens"] = eff
            if isinstance(mt, int) and mt > 0 and eff < mt:
                # 只在真的裁剪时留痕，方便回答“为什么输出被截断”
                log("max_tokens 被裁剪：请求 %d -> %d（cap=%s, avail=%d）" % (mt, eff, mt_cap or "不限", avail))
        return payload, None

    def _forward_sse(self, payload):
        cfg = load_config()
        port = int(cfg["serve_port"])
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/v1/chat/completions",
                data=data,
                headers={"Content-Type": "application/json", "Accept": "text/event-stream"},
                method="POST",
            )
            try:
                resp = urllib.request.urlopen(req, timeout=None)
            except urllib.error.HTTPError as e:
                msg = e.read().decode("utf-8", "replace")
                # GPU 瞬时错误会让引擎摘除模型（503 model is unavailable）：
                # 自动重启引擎并重试这一次请求，避免压测/长会话中断。
                _can_relaunch = (time.time() - float(SERVE.get("last_recover") or 0)) > 20
                if e.code == 503 and "model is unavailable" in msg and _can_relaunch and recover_serve(force=True):
                    req2 = urllib.request.Request(
                        f"http://127.0.0.1:{port}/v1/chat/completions",
                        data=data,
                        headers={"Content-Type": "application/json", "Accept": "text/event-stream"},
                        method="POST",
                    )
                    resp = urllib.request.urlopen(req2, timeout=None)
                else:
                    raise
        except urllib.error.HTTPError as e:
            msg = e.read().decode("utf-8", "replace")
            return self._err(502, f"loom-serve HTTP {e.code}: {msg[:2000]}")
        except Exception as e:
            return self._err(502, f"无法连接 loom-serve: {e}")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            client_gone = False
            while True:
                chunk = resp.read1(4096) if hasattr(resp, "read1") else resp.read(4096)
                if not chunk:
                    break
                if client_gone:
                    continue  # 客户端已断开：继续读完上游，避免掐断引擎导致 GPU 队列故障
                try:
                    self.wfile.write(chunk)
                    self.wfile.flush()
                except Exception:
                    client_gone = True
        except Exception:
            pass
        finally:
            try:
                resp.close()
            except Exception:
                pass

    def _chat_proxy(self, body):
        payload, err = self._chat_payload(body)
        if err:
            return self._err(400, err)
        return self._forward_sse(payload)

    def _oai_err(self, code, msg):
        raw = json.dumps({"error": {"message": msg, "type": "invalid_request_error",
                                    "code": "CONTEXT_OVERFLOW" if code == 400 else "UPSTREAM_ERROR"}},
                         ensure_ascii=False).encode("utf-8")
        self._send(code, raw=raw, ctype="application/json; charset=utf-8")

    def _oai_models(self):
        d = serve_status()
        models = d.get("models") or []
        data = [{"id": m.get("id"), "object": "model", "owned_by": "loom",
                 "context_length": m.get("context_length")} for m in models if m.get("id")]
        self._json({"object": "list", "data": data})

    def _oai_chat(self, body):
        """OpenAI 兼容入口（/v1/chat/completions），走同一套上下文护栏，错误用 OpenAI 格式返回。"""
        want_stream = bool(body.get("stream", False))
        payload, err = self._chat_payload(body)
        if err:
            return self._oai_err(400, err)
        payload["stream"] = want_stream
        if want_stream:
            return self._forward_sse(payload)
        cfg = load_config()
        port = int(cfg["serve_port"])
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/v1/chat/completions",
                data=data,
                headers={"Content-Type": "application/json", "Accept": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=None) as resp:
                raw = resp.read()
            self._send(200, raw=raw, ctype="application/json; charset=utf-8")
        except urllib.error.HTTPError as e:
            msg = e.read().decode("utf-8", "replace")
            try:
                j = json.loads(msg)
                m = j.get("error", {}).get("message") or msg
            except Exception:
                m = msg
            if "insufficient completion capacity" in m.lower() or "RESOURCE_EXHAUSTED" in msg:
                m = ("引擎剩余「补全容量」不足（上下文保留过多）。降低 max_tokens、换用更小上下文的包"
                     "（如 256K/128K），或减少并发/输入长度后重试。原始信息：%s" % m)
            elif "context" in m.lower() or "INVALID_ARGUMENT" in msg:
                m = ("输入或输出超出模型上下文（%s）。当前包上下文有限；"
                     "可在设置里调大「生成包上下文」后重新生成该模型包。" % m)
            return self._oai_err(400 if e.code == 400 else 502, m)
        except Exception as e:
            return self._oai_err(502, f"无法连接 loom-serve: {e}")


    def _oai_embeddings(self, body):
        """OpenAI 兼容入口（/v1/embeddings）：透传到当前引擎（llama-server --embedding 或 loom-serve）。"""
        payload = dict(body or {})
        if not payload.get("model"):
            st = serve_status()
            models = st.get("models") or []
            if models:
                payload["model"] = models[0].get("id")
        cfg = load_config()
        port = int(cfg["serve_port"])
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/v1/embeddings",
                data=data,
                headers={"Content-Type": "application/json", "Accept": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=None) as resp:
                raw = resp.read()
            self._send(200, raw=raw, ctype="application/json; charset=utf-8")
        except urllib.error.HTTPError as e:
            msg = e.read().decode("utf-8", "replace")
            return self._json({"ok": False, "error": f"embeddings HTTP {e.code}: {msg[:300]}"}, 502)
        except Exception as e:
            return self._json({"ok": False, "error": "无法连接引擎: %s" % e}, 502)

    # ---- kernels
    def _kernels_root(self):
        cfg = load_config()
        root = Path(cfg.get("workdir") or str(KERNELS)).resolve()
        return root

    def _safe_path(self, rel):
        root = self._kernels_root()
        target = (root / rel).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            return None
        return target

    def _kernels_list(self):
        root = self._kernels_root()
        items = []
        for f in root.rglob("*"):
            if f.is_file() and f.suffix in (".loom", ".loom-test", ".json", ".hsaco", ".txt", ".md"):
                rel = f.relative_to(root).as_posix()
                items.append(
                    {
                        "path": rel,
                        "size": f.stat().st_size,
                        "mtime": f.stat().st_mtime,
                        "kind": "template" if rel.startswith("templates/") else ("output" if rel.startswith("out/") else "file"),
                    }
                )
        items.sort(key=lambda x: (x["kind"], x["path"]))
        return {"ok": True, "root": str(root), "data": items}

    def _kernels_read(self, rel):
        target = self._safe_path(rel)
        if not target or not target.is_file():
            return {"ok": False, "error": "文件不存在"}
        if target.stat().st_size > 4 * 1024 * 1024:
            return {"ok": False, "error": "文件过大（>4MB）"}
        return {"ok": True, "path": rel, "content": target.read_text("utf-8", errors="replace")}

    def _kernels_save(self, body):
        rel = (body.get("path") or "").replace("\\", "/").strip()
        if not rel or ".." in rel:
            return {"ok": False, "error": "非法路径"}
        target = self._safe_path(rel)
        if not target:
            return {"ok": False, "error": "路径越界"}
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body.get("content") or "", "utf-8")
        return {"ok": True, "path": rel, "size": target.stat().st_size}

    def _kernels_compile(self, body):
        rel = (body.get("path") or "").replace("\\", "/")
        target = self._safe_path(rel)
        if not target or not target.is_file():
            return {"ok": False, "error": "源文件不存在"}
        fmt = body.get("format") or "amdgpu-hsaco"
        tgt = body.get("target") or "amdgpu:gfx1151"
        out_rel = (body.get("output") or "").strip()
        if not out_rel:
            stem = Path(rel).stem
            out_rel = f"out/{stem}.hsaco" if fmt == "amdgpu-hsaco" else f"out/{stem}.{fmt}"
        out = self._safe_path(out_rel)
        if not out:
            return {"ok": False, "error": "输出路径越界"}
        out.parent.mkdir(parents=True, exist_ok=True)
        args = [exe("loom-compile.exe"), str(target), f"--target={tgt}", f"--format={fmt}", f"--output={out}"]
        code, so, se = run_capture(args, cwd=self._kernels_root(), timeout=600)
        ok = code == 0 and out.is_file()
        return {
            "ok": ok,
            "returncode": code,
            "stdout": so,
            "stderr": se,
            "output": out_rel,
            "output_size": out.stat().st_size if out.is_file() else 0,
        }

    def _kernels_check(self, body):
        rel = (body.get("path") or "").replace("\\", "/")
        target = self._safe_path(rel)
        if not target or not target.is_file():
            return {"ok": False, "error": "文件不存在"}
        args = [exe("loom-check.exe"), str(target)]
        code, so, se = run_capture(args, cwd=self._kernels_root(), timeout=600)
        return {"ok": code == 0, "returncode": code, "stdout": so, "stderr": se}

    def _kernels_run(self, body):
        rel = (body.get("path") or "").replace("\\", "/")
        target = self._safe_path(rel)
        if not target or not target.is_file():
            return {"ok": False, "error": "源文件不存在"}
        args = [exe("loom-run.exe"), str(target)]
        device = body.get("device") or load_config()["device"]
        args.append(f"--device={device}")
        if body.get("root"):
            args.append(f"--root={body['root']}")
        for inp in body.get("inputs") or []:
            kind = (inp.get("kind") or "value").strip()
            spec = (inp.get("spec") or inp.get("v") or "").strip()
            if not spec:
                continue
            if kind == "value":
                args.append(f"--kernel-input-value={spec}")
            else:
                args.append(f'--kernel-input-buffer={spec}')
        if body.get("workgroups"):
            args.append(f"--workgroup-count={body['workgroups']}")
        if body.get("expected_max"):
            args.append(f"--output-max-element-count={body['expected_max']}")
        code, so, se = run_capture(args, cwd=self._kernels_root(), timeout=600)
        return {"ok": code == 0, "returncode": code, "stdout": so, "stderr": se}

    def _kernels_samples(self):
        """模型包内可用的 .loom 样例（只读，供算子工作台引用）。"""
        samples = []
        try:
            for pkg in scan_packages():
                pdir = Path(pkg["path"]) / "program"
                if pdir.is_dir():
                    for f in sorted(pdir.glob("*.loom")):
                        samples.append({"pkg": pkg["id"], "path": str(f), "size": f.stat().st_size})
        except Exception:
            pass
        return {"ok": True, "data": samples}

    def _kernels_templates(self):
        root = self._kernels_root()
        files = []
        tdir = root / "templates"
        if tdir.is_dir():
            for f in sorted(tdir.rglob("*.loom")):
                files.append({"path": f.relative_to(root).as_posix(), "size": f.stat().st_size})
        return {"ok": True, "data": files}

    def _kernels_copy_sample(self, q):
        src = Path((q.get("path") or [""])[0])
        if not src.is_file() or src.suffix != ".loom":
            return {"ok": False, "error": "无效样例文件"}
        allowed = False
        try:
            for pkg in scan_packages():
                pdir = (Path(pkg["path"]) / "program")
                if not pdir.is_dir():
                    continue
                try:
                    src.resolve().relative_to(pdir.resolve())
                    allowed = True
                    break
                except ValueError:
                    continue
        except Exception:
            pass
        if not allowed:
            return {"ok": False, "error": "样例不在已知模型包 programs 内"}
        root = self._kernels_root()
        dst = root / "out" / (src.stem + "_sample.loom")
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(src.read_bytes())
        rel = dst.relative_to(root).as_posix()
        return {"ok": True, "path": rel, "content": dst.read_text("utf-8", errors="replace")}

    # ---- 模型导入 / 算子生成
    def _pkg_dirs(self):
        cfg = load_config()
        dirs = [d for d in (cfg.get("package_dirs") or []) if d]
        for key in ("templates_dir", "generated_dir"):
            d = cfg.get(key)
            if d:
                dirs.append(d)
        out = []
        for d in dirs:
            if d not in out:
                out.append(d)
        return out

    def _gguf_files(self):
        """列出本机可用的 GGUF 文件（HF 缓存 + 包目录 + 生成目录）。"""
        cfg = load_config()
        roots = []
        for d in (cfg.get("package_dirs") or []) + [cfg.get("generated_dir") or ""]:
            if d and Path(d).is_dir():
                roots.append(Path(d))
        out = []
        seen = set()

        def add(f):
            try:
                k = str(f.resolve()).lower()
            except Exception:
                return
            if k in seen:
                return
            seen.add(k)
            try:
                st = f.stat()
            except OSError:
                return
            n = f.name.lower()
            out.append(
                {
                    "path": str(f),
                    "name": f.name,
                    "dir": str(f.parent),
                    "size": st.st_size,
                    "size_label": _human(st.st_size),
                    "main": not n.startswith(("mtp-", "nextn-")) and "mmproj" not in n,
                }
            )

        for root in roots:
            for d in sorted(root.glob("models--*")):
                snaps = d / "snapshots"
                if snaps.is_dir():
                    for snap in snaps.iterdir():
                        if snap.is_dir():
                            for f in snap.glob("*.gguf"):
                                add(f)
            for f in root.glob("*.gguf"):
                add(f)
            for g in root.glob("*"):
                if g.is_dir() and not g.name.startswith("models--"):
                    for f in g.glob("*.gguf"):
                        add(f)
        out.sort(key=lambda x: (-x["size"], x["name"]))
        return {"ok": True, "data": out[:300], "total": len(out)}

    def _models_templates(self):
        try:
            return {"ok": True, "data": ggufgen.list_templates(self._pkg_dirs())}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    @staticmethod
    def _pick_main_gguf(path):
        """路径可能是目录或文件：目录时挑体积最大的主权重（排除 mtp/mmproj/draft）。"""
        p = Path(str(path or "").strip().strip('"').strip("'"))
        if p.is_dir():
            cands = [f for f in p.glob("*.gguf")
                     if not (f.name.lower().startswith(("mtp-", "nextn-"))
                             or "mmproj" in f.name.lower() or "dflash" in f.name.lower())]
            if not cands:
                return None
            return max(cands, key=lambda f: f.stat().st_size)
        return p if p.is_file() else None

    def _models_inspect(self, path):
        if not path:
            return {"ok": False, "error": "缺少 GGUF 路径"}
        f = self._pick_main_gguf(path)
        if f is None:
            return {"ok": False, "error": "该路径下没有可用的主权重 GGUF（mtp/mmproj 等辅助文件不能单独使用）: %s" % path}
        return ggufgen.inspect_gguf(str(f), self._pkg_dirs())

    def _models_generate(self, body):
        path = (body.get("path") or "").strip()
        if not path and body.get("package"):
            pkg = Path(str(body["package"]))
            cands = []
            if (pkg / "parameter").is_dir():
                for f in (pkg / "parameter").glob("*.gguf"):
                    n = f.name.lower()
                    if n.startswith(("mtp-", "nextn-")) or "mmproj" in n:
                        continue
                    cands.append(f)
            if cands:
                cands.sort(key=lambda f: -f.stat().st_size)
                path = str(cands[0])
            else:
                return {"ok": False, "error": "该模型包内没有主 GGUF 权重（parameter/*.gguf 缺失）"}
        if not path:
            return {"ok": False, "error": "缺少 GGUF 路径"}
        _f = self._pick_main_gguf(path)
        if _f is None:
            return {"ok": False, "error": "该路径下没有可用的主权重 GGUF: %s" % path}
        path = str(_f)
        cfg = load_config()
        gen_dir = Path(cfg.get("generated_dir") or str(PACKAGES))
        gen_dir.mkdir(parents=True, exist_ok=True)
        logs = []
        # 从已有包卡片点「生成算子」：目标就是该包目录（原地升级），而不是新建同名包
        _name = body.get("name")
        if not _name and body.get("package"):
            _name = Path(str(body["package"])).name
        if not _name:
            # GGUF 位于某个模型包内（.../<pkg>/parameter/x.gguf）时沿用包目录名，实现原地升级
            try:
                _anc = Path(path).resolve()
                for _p in _anc.parents:
                    if (_p / "model.json").is_file():
                        _name = _p.name
                        break
            except Exception:
                _name = None

        def _log(msg):
            logs.append(str(msg))

        try:
            r = ggufgen.generate(
                path,
                str(gen_dir),
                self._pkg_dirs(),
                name=_name,
                display=body.get("display"),
                template=body.get("template") or None,
                templates_root=str(cfg.get("templates_dir") or TEMPLATES_DIR),
                log=_log,
                mmproj_path=body.get("mmproj") or None,
                force=bool(body.get("force")),
            )
            r["logs"] = logs
            if r.get("ok"):
                invalidate_packages()
            return r
        except Exception as e:
            return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}

    def _models_import(self, body):
        path = (body.get("path") or "").strip().strip('"').strip("'").strip()
        if not path:
            return {"ok": False, "error": "缺少 GGUF 路径"}
        p = Path(path)
        if p.is_dir():
            # 允许直接给目录：挑体积最大的主权重（排除 mtp/mmproj/draft）
            cands = [f for f in p.glob("*.gguf")
                     if not (f.name.lower().startswith(("mtp-", "nextn-"))
                             or "mmproj" in f.name.lower() or "dflash" in f.name.lower())]
            if not cands:
                return {"ok": False, "error": "目录里没有可导入的 .gguf 主权重: %s" % path}
            p = max(cands, key=lambda f: f.stat().st_size)
            path = str(p)
        if not p.is_file():
            return {"ok": False, "error": "文件不存在: %s" % path}
        cfg = load_config()
        gen_dir = Path(cfg.get("generated_dir") or str(PACKAGES))
        gen_dir.mkdir(parents=True, exist_ok=True)
        try:
            r = ggufgen.import_model(path, str(gen_dir), name=body.get("name"), display=body.get("display"))
            if r.get("ok"):
                invalidate_packages()
            return r
        except Exception as e:
            return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}


    def _repos_files(self, repo, name):
        try:
            return ggufgen.list_repo_files(repo, name)
        except Exception as e:
            return {"ok": False, "error": str(e), "data": []}

    def _models_download(self, body):
        if not body.get("repo") or not body.get("file"):
            return {"ok": False, "error": "缺少 repo/file"}
        with DL_LOCK:
            if DL_STATE.get("active"):
                # 已完成/已失败但标志没落的残留状态：先释放再开始
                if DL_STATE.get("done") or DL_STATE.get("error"):
                    DL_STATE.update({"active": False})
                else:
                    return {"ok": False, "error": "已有下载任务进行中"}
        ddir = Path(load_config().get("download_dir") or (MODELS / "downloads"))
        ddir.mkdir(parents=True, exist_ok=True)
        t = threading.Thread(
            target=_download_worker,
            args=(body.get("source") or "hf", body["repo"], body["file"], ddir),
            daemon=True,
        )
        t.start()
        return {"ok": True, "dir": str(ddir)}

    def _repos_search(self, repo, query):
        cfg = load_config()
        repo = repo or cfg.get("repo") or "hf"
        if not str(query).strip():
            return {"ok": False, "error": "缺少查询词"}
        try:
            return ggufgen.search_repo(repo, query, token=(cfg.get("ms_token") or "").strip() or None)
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # ---- config save
    def _save_cfg(self, body):
        cfg = load_config()
        _deep_merge(cfg, body or {})
        save_config(cfg)
        return {"ok": True, "data": cfg}

    # ---- shutdown
    def _shutdown_all(self):
        try:
            serve_stop()
        except Exception:
            pass
        time.sleep(0.3)
        os._exit(0)


# ------------------------------------------------------------------ main

def _start_metrics_loop():
    """后台常驻 PowerShell 采集指标（1s 一次），写 metrics-latest.json。"""
    script = HERE / "collect_metrics_loop.ps1"
    if not script.exists():
        return
    try:
        subprocess.Popen(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script),
             "-OutFile", str(DIAG)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=0x00000008,
        )
    except Exception as e:
        print("metrics loop start failed:", e)


def main():
    cfg = load_config()
    port = int(cfg.get("manager_port") or 8788)
    ThreadingHTTPServer.allow_reuse_address = False
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError as e:
        print(f"[loom-gui] 端口 {port} 绑定失败: {e}")
        sys.exit(1)
    print(f"[loom-gui] manager → http://127.0.0.1:{port}  (loom-serve 目标端口 {cfg['serve_port']})")
    # 默认不自动打开浏览器：桌面客户端（WebView2 内嵌）启动后端时不需要外部浏览器窗口，
    # 只有显式 --open-browser（例如命令行手动跑）时才弹默认浏览器。
    if "--open-browser" in sys.argv:
        threading.Thread(target=lambda: (time.sleep(0.8), webbrowser.open(f"http://127.0.0.1:{port}")), daemon=True).start()
    threading.Thread(target=_autoheal_loop, daemon=True).start()
    # 首次启动：本机缺引擎就自动下载（全新电脑无需先装 Lemonade）
    if cfg.get("auto_update_engines", True):
        _eng_root = cfg.get("engine_dir") or str(ENGINES_DIR)
        _est = engines.status(_eng_root, cfg.get("loom_dir") or "", cfg.get("llama_server") or "")

        def _ensure_engines():
            log("[engines] 自检: loom=%s llama=%s" % (_est["loom"]["ready"], _est["llama"]["ready"]))
            r = engines.ensure(_eng_root, cfg.get("loom_dir") or "",
                               cfg.get("llama_server") or "", log=log)
            if r:
                c = load_config()
                if (r.get("loom") or {}).get("ok"):
                    c["loom_dir"] = r["loom"]["dir"]
                if (r.get("llama") or {}).get("ok"):
                    c["llama_server"] = r["llama"]["path"]
                save_config(c)
                log("[engines] 自动安装完成: %s" % r)

        if not (_est["loom"]["ready"] and _est["llama"]["ready"]):
            threading.Thread(target=_ensure_engines, daemon=True).start()
    _start_metrics_loop()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
