# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 qyidc
"""引擎下载/自更新：Loom（PyPI hrx-loom 轮子）与 llama.cpp（GitHub 发布包）。

目标：全新机器不依赖 Lemonade——首次启动自动把两个引擎下载到本地
`<app>/engines/<engine>/<version>/`，之后只依赖这两个本地引擎。
"""
from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

UA = {"User-Agent": "loom-gui/1.0 (+local)"}
PYPI_JSON = "https://pypi.org/pypi/hrx-loom/json"
GH_API = "https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=15"

PROG_LOCK = threading.Lock()
PROG = {"which": None, "active": False, "phase": "", "got": 0, "total": 0,
        "error": None, "info": None, "done": None}


def _p(**kw):
    with PROG_LOCK:
        PROG.update(kw)


def progress():
    with PROG_LOCK:
        return dict(PROG)


def _http(url, timeout=60):
    req = urllib.request.Request(url, headers=UA)
    return urllib.request.urlopen(req, timeout=timeout)


def _json(url, timeout=60):
    with _http(url, timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _download(url, dest: Path, phase="下载中"):
    dest.parent.mkdir(parents=True, exist_ok=True)
    with _http(url, timeout=120) as r, open(dest, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        _p(phase=phase, got=0, total=total)
        got = 0
        while True:
            buf = r.read(1 << 20)
            if not buf:
                break
            f.write(buf)
            got += len(buf)
            _p(got=got)
    return dest


def _run(exe, cwd=None, args=None):
    try:
        cmd = [str(exe)] + list(args or [])
        out = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=25,
                             creationflags=0x08000000)
        return (out.stdout or "") + (out.stderr or "")
    except Exception as e:
        return "ERR %s" % e


def _version_of(path: Path, args=("--version",)):
    if not path or not Path(path).is_file():
        return ""
    txt = _run(path, args=args)
    first = " ".join(txt.strip().splitlines()[:2])[:120]
    return first


def loom_ok(d: str | Path) -> bool:
    try:
        return bool(d) and (Path(d) / "loom-serve.exe").is_file()
    except Exception:
        return False


def llama_ok(p: str | Path) -> bool:
    try:
        return bool(p) and Path(p).is_file() and Path(p).suffix.lower() == ".exe"
    except Exception:
        return False


def status(root, loom_dir="", llama=""):
    root = Path(root)
    looms = []
    base = root / "loom"
    if base.is_dir():
        for d in sorted(base.iterdir(), reverse=True):
            if loom_ok(d):
                looms.append({"dir": str(d), "version": d.name})
    llamas = []
    lbase = root / "llama"
    if lbase.is_dir():
        for d in sorted(lbase.iterdir(), reverse=True):
            for exe in d.rglob("llama-server.exe"):
                llamas.append({"path": str(exe), "version": d.name})
                break
    cur_loom = str(loom_dir or "") if loom_ok(loom_dir) else (looms[0]["dir"] if looms else "")
    cur_llama = str(llama or "") if llama_ok(llama) else (llamas[0]["path"] if llamas else "")
    return {
        "loom": {
            "ready": bool(cur_loom),
            "dir": cur_loom,
            "version": (looms[0]["version"] if looms and not loom_dir else
                        (Path(cur_loom).name if cur_loom else "")),
            "versions": looms,
            "version_text": _version_of(Path(cur_loom) / "loom-serve.exe") if cur_loom else "",
        },
        "llama": {
            "ready": bool(cur_llama),
            "path": cur_llama,
            "version": (llamas[0]["version"] if llamas and not llama else
                        (Path(cur_llama).parent.name if cur_llama else "")),
            "versions": llamas,
            "version_text": _version_of(Path(cur_llama)) if cur_llama else "",
        },
    }


def install_loom(root, log=print):
    """从 PyPI 取最新 hrx-loom 的 win_amd64 轮子，解出 scripts/ 下的引擎二进制。"""
    root = Path(root)
    _p(which="loom", active=True, phase="查询 PyPI", got=0, total=0, error=None, done=None)
    try:
        j = _json(PYPI_JSON)
        ver = j["info"]["version"]
        files = [f for f in (j.get("releases", {}).get(ver) or []) if "win_amd64" in f["filename"]]
        if not files:
            raise RuntimeError("PyPI 上没有 win_amd64 轮子")
        f = sorted(files, key=lambda x: x.get("upload_time") or "")[-1]
        log("[engines] loom %s <- %s" % (ver, f["filename"]))
        tmp = root / "_tmp"
        whl = _download(f["url"], tmp / f["filename"], phase="下载 loom %s" % ver)
        dest = root / "loom" / ver
        if dest.exists():
            shutil.rmtree(dest, ignore_errors=True)
        dest.mkdir(parents=True, exist_ok=True)
        n = 0
        with zipfile.ZipFile(whl) as z:
            for name in z.namelist():
                if ".data/scripts/" in name and not name.endswith("/"):
                    out = dest / Path(name).name
                    with z.open(name) as src, open(out, "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    n += 1
        whl.unlink(missing_ok=True)
        try:
            (tmp).rmdir()
        except Exception:
            pass
        if not loom_ok(dest):
            raise RuntimeError("轮子里没有 loom-serve.exe")
        log("[engines] loom 安装完成: %s（%d 个文件）" % (dest, n))
        _p(active=False, phase="完成", done={"loom": str(dest), "version": ver})
        return {"ok": True, "dir": str(dest), "version": ver}
    except Exception as e:
        log("[engines] loom 安装失败: %s" % e)
        _p(active=False, error=str(e))
        return {"ok": False, "error": str(e)}


def install_llama(root, log=print):
    """从 GitHub 取 llama.cpp 的 win-vulkan-x64 发布包（失败退 cpu-x64）。"""
    root = Path(root)
    _p(which="llama", active=True, phase="查询 GitHub", got=0, total=0, error=None, done=None)
    try:
        rels = _json(GH_API)
        pick = None
        for r in rels:
            names = {a["name"]: a for a in r.get("assets") or []}
            for pat in ("win-vulkan-x64", "win-cpu-x64"):
                for nm, a in names.items():
                    if nm.startswith("llama-") and nm.endswith(".zip") and pat in nm:
                        pick = (r["tag_name"], nm, a)
                        break
                if pick:
                    break
            if pick:
                break
        if not pick:
            raise RuntimeError("GitHub 上没有 Windows 发布包")
        tag, name, asset = pick
        log("[engines] llama %s <- %s" % (tag, name))
        tmp = root / "_tmp"
        zp = _download(asset["browser_download_url"], tmp / name, phase="下载 llama %s" % tag)
        dest = root / "llama" / tag
        if dest.exists():
            shutil.rmtree(dest, ignore_errors=True)
        dest.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(zp) as z:
            z.extractall(dest)
        zp.unlink(missing_ok=True)
        try:
            (tmp).rmdir()
        except Exception:
            pass
        exe = next(iter(dest.rglob("llama-server.exe")), None)
        if not exe:
            raise RuntimeError("压缩包里没有 llama-server.exe")
        log("[engines] llama 安装完成: %s" % exe)
        _p(active=False, phase="完成", done={"llama": str(exe), "version": tag})
        return {"ok": True, "path": str(exe), "version": tag}
    except Exception as e:
        log("[engines] llama 安装失败: %s" % e)
        _p(active=False, error=str(e))
        return {"ok": False, "error": str(e)}


def install(which, root, log=print):
    which = (which or "").lower()
    if which == "loom":
        return install_loom(root, log)
    if which == "llama":
        return install_llama(root, log)
    return {"ok": False, "error": "未知引擎: %s" % which}


def ensure(root, loom_dir="", llama="", log=print):
    """首次启动用：缺哪个装哪个（后台线程里跑）。"""
    out = {}
    st = status(root, loom_dir, llama)
    if not st["loom"]["ready"]:
        out["loom"] = install_loom(root, log)
    if not st["llama"]["ready"]:
        out["llama"] = install_llama(root, log)
    return out


def ensure_async(root, loom_dir="", llama="", log=print):
    t = threading.Thread(target=ensure, args=(root, loom_dir, llama, log), daemon=True)
    t.start()
    return t
