# -*- coding: utf-8 -*-
"""把 ggufgen.download_file 换成「分片并发 + 断点续传 + 停滞重试」实现。"""
import io, pathlib, re, sys

P = pathlib.Path(r"C:\ai\loom-gui\ggufgen.py")
src = P.read_text("utf-8")

new = '''def _dl_url(source, repo, relpath):
    if (source or "hf") == "modelscope":
        return ("https://modelscope.cn/api/v1/models/%s/repo?Revision=master&FilePath=%s"
                % (urlquote(repo), urlquote(relpath)))
    return ("https://huggingface.co/%s/resolve/main/%s?download=true" % (repo, urlquote(relpath)))


def _dl_probe(url, timeout=20):
    """返回 (总字节, 是否支持 Range)。"""
    req = urllib.request.Request(url, headers={"User-Agent": "LoomConsole/1.0", "Range": "bytes=0-0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        cr = r.headers.get("Content-Range") or ""
        if r.status == 206 and "/" in cr:
            try:
                return int(cr.rsplit("/", 1)[1]), True
            except Exception:
                pass
        return int(r.headers.get("Content-Length") or 0), False


def download_file(source, repo, relpath, dest, progress=None, timeout=25, segments=8):
    """下载单个文件（分片并发 + 断点续传 + 停滞重试）。

    - 先探测总大小与 Range 支持；支持则按 segments 片并发拉取，写入同一 .part 文件。
    - 断点信息写在 <tmp>.json，中断后重下同一文件可从已完成进度继续。
    - 单连接读超时 = timeout 秒，超时视为停滞，从当前偏移重试（最多 4 次）。
    """
    repo = str(repo or "").strip()
    relpath = str(relpath or "").strip()
    if not repo or not relpath:
        return {"ok": False, "error": "缺少仓库或文件路径"}
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    meta_path = Path(str(tmp) + ".json")
    url = _dl_url(source, repo, relpath)
    try:
        total, range_ok = _dl_probe(url, timeout=max(15, timeout))
        if not total or total <= 0:
            return {"ok": False, "error": "远端未返回文件大小（可能需要登录或文件不存在）"}
        if not range_ok:
            segments = 1
        segments = max(1, min(int(segments or 1), 16))

        # 断点信息
        segs = None
        if tmp.exists() and meta_path.is_file():
            try:
                m = json.loads(meta_path.read_text("utf-8"))
                if int(m.get("total") or 0) == total and m.get("segments"):
                    segs = [{"start": int(s["start"]), "end": int(s["end"]), "done": int(s.get("done") or 0)}
                            for s in m["segments"]]
            except Exception:
                segs = None
        if not segs:
            if tmp.exists():
                tmp.unlink()
            size = (total + segments - 1) // segments
            segs = [{"start": i * size, "end": min(total, (i + 1) * size), "done": 0}
                    for i in range(segments) if i * size < total]

        fh = open(tmp, "r+b" if tmp.exists() else "w+b")
        fh.seek(total - 1)
        fh.write(b"\\0")          # 预分配（稀疏），让进度/续传有稳定长度
        fh.seek(0)

        lock = threading.Lock()
        state = {"last": 0.0, "err": None}

        def report(force=False):
            now = time.time()
            if not force and now - state["last"] < 0.15:
                return
            state["last"] = now
            got = sum(s["done"] for s in segs)
            try:
                meta_path.write_text(json.dumps({"total": total, "url": url, "segments": segs}, ensure_ascii=False), "utf-8")
            except Exception:
                pass
            if progress:
                try:
                    progress(got, total)
                except Exception:
                    pass

        def run_seg(seg):
            pos = seg["start"] + seg["done"]
            attempts = 0
            while pos < seg["end"]:
                try:
                    headers = {"User-Agent": "LoomConsole/1.0"}
                    if segs and len(segs) > 1:
                        headers["Range"] = "bytes=%d-%d" % (pos, seg["end"] - 1)
                    req = urllib.request.Request(url, headers=headers)
                    with urllib.request.urlopen(req, timeout=max(10, timeout)) as r:
                        if r.status not in (200, 206):
                            raise IOError("HTTP %s" % r.status)
                        while pos < seg["end"]:
                            chunk = r.read(min(4 << 20, seg["end"] - pos))
                            if not chunk:
                                raise IOError("连接提前结束")
                            with lock:
                                fh.seek(pos)
                                fh.write(chunk)
                                seg["done"] += len(chunk)
                            pos += len(chunk)
                            report()
                    if len(segs) == 1:
                        return
                except Exception as e:
                    attempts += 1
                    if attempts >= 4:
                        state["err"] = "%s" % e
                        raise
                    time.sleep(min(8, 1.5 * attempts))
                    # 单流失败后若已支持 Range，改为分片重试
                    if len(segs) == 1:
                        raise

        report(force=True)
        errs = []
        if len(segs) == 1:
            run_seg(segs[0])
        else:
            import concurrent.futures as _cf
            with _cf.ThreadPoolExecutor(max_workers=len(segs)) as ex:
                futs = [ex.submit(run_seg, s) for s in segs]
                for fu in futs:
                    try:
                        fu.result()
                    except Exception as e:
                        errs.append("%s" % e)
        fh.flush()
        fh.close()
        if errs:
            raise IOError("分片下载失败：" + "；".join(errs[:3]))
        report(force=True)
        os.replace(str(tmp), str(dest))
        try:
            meta_path.unlink()
        except Exception:
            pass
        return {"ok": True, "path": str(dest), "bytes": dest.stat().st_size}
    except Exception as e:
        try:
            fh.close()
        except Exception:
            pass
        return {"ok": False, "error": "下载失败: %s" % e}
'''

pat = re.compile(r"def download_file\(source, repo, relpath, dest, progress=None, timeout=60\):.*?\n        return \{\"ok\": False, \"error\": \"下载失败: %s\" % e\}\n", re.S)
if "def _dl_probe(" in src:
    print("already patched")
else:
    src2, n = pat.subn(new.rstrip() + "\n", src, count=1)
    if not n:
        print("PATTERN NOT FOUND"); sys.exit(1)
    P.write_text(src2, "utf-8")
    print("patched ok", len(src2))

# 确保 threading / os 已导入
head = P.read_text("utf-8")
need = []
if "import threading" not in head:
    need.append("import threading")
if not re.search(r"^import os\b", head, re.M):
    need.append("import os")
if need:
    first = head.index("\n")
    head = head[:first + 1] + "\n".join(need) + "\n" + head[first + 1:]
    P.write_text(head, "utf-8")
    print("added imports:", need)
