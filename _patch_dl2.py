# -*- coding: utf-8 -*-
"""v33：下载进度可观测（速度/ETA/分片/来源）+ 前端展示。"""
import pathlib, re, sys

P = pathlib.Path(r"C:\ai\loom-gui\server.py")
s = P.read_text("utf-8")
MARK = "v33"

old_worker_start = "def _download_worker(source, repo, file, dest_dir):"
if old_worker_start not in s:
    print("worker not found"); sys.exit(1)

new_worker = '''def _download_worker(source, repo, file, dest_dir):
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
    if not str(dest).lower().endswith(".gguf"):
        with DL_LOCK:
            DL_STATE.update({"pkg": str(dest), "done": True})
        return
    try:
        with DL_LOCK:
            DL_STATE["pkg"] = "importing"
        res = ggufgen.import_model(str(dest), str(PACKAGES), name=Path(dest).stem)
        if isinstance(res, dict) and res.get("ok"):
            name = res.get("package") or res.get("name")
            with DL_LOCK:
                DL_STATE.update({"pkg": name or str(dest)})
            invalidate_packages()
        else:
            with DL_LOCK:
                DL_STATE["error"] = "下载完成但导入失败: %s" % (res.get("error") if isinstance(res, dict) else res)
    except Exception as e:
        with DL_LOCK:
            DL_STATE["error"] = "导入异常: %s" % e
    with DL_LOCK:
        DL_STATE.update({"active": False, "done": True})
'''

# 用起止定位替换整个 _download_worker 函数体
i = s.index(old_worker_start)
j = s.index("def models_delete(", i)
s = s[:i] + new_worker + "\n\n" + s[j:]

# DOWNLOAD 请求带 source/repo 记录 + 日志
s = s.replace(
    '''        t = threading.Thread(
            target=_download_worker,
            args=(body.get("source") or "hf", body["repo"], body["file"], ddir),
            daemon=True,
        )''',
    '''        t = threading.Thread(
            target=_download_worker,
            args=(body.get("source") or "hf", body["repo"], body["file"], ddir),
            daemon=True,
        )''')

P.write_text(s, "utf-8")
print("server worker patched", len(s))
