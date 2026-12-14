import io, pathlib, re
p = pathlib.Path("server.py"); s = p.read_text("utf-8")
bak = p.with_suffix(".py.bak_v47"); bak.write_text(s, "utf-8")

# 1) 稳定模式影子包
anchor = "def serve_start(pkg_path, device=None, pkgs=None, engine=None):"
helper = '''def _stability_shadow(pkg, ctx=32768, prefill=512):
    """给模型包做一份「稳定模式」影子包：junction 复用 parameter/program，
    只改 model.json 的上下文/预填充/投机深度，用于绕过 GPU 驱动 DATA_LOSS。"""
    import json as _json, subprocess as _sp
    from pathlib import Path as _P
    src = _P(pkg)
    dst = _P(load_config().get("generated_dir") or (HERE / "packages")) / ("_stability_" + src.name)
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
            ex["context_capacity"] = min(int(ex.get("context_capacity") or ctx), ctx)
            ex["prefill_capacity"] = min(int(ex.get("prefill_capacity") or prefill), prefill)
            ex["draft_depth"] = 0
        mj.write_text(_json.dumps(d, ensure_ascii=False, indent=1), "utf-8")
        log("[stability] 影子包: %s (ctx=%d, prefill=%d, draft=0)" % (dst, ctx, prefill))
        return str(dst)
    except Exception as e:
        log("[stability] 影子包失败: %s" % e)
        return str(src)


'''
assert anchor in s
s = s.replace(anchor, helper + anchor, 1)

# 2) loom 分支里按稳定模式替换包路径
old = '''    with SERVE_LOCK:
        SERVE["engine"] = engine'''
new = '''    with SERVE_LOCK:
        SERVE["engine"] = engine
    try:
        if (engine or "loom") == "loom" and pkg_path and (cfg.get("serve", {}) or {}).get("stability_mode"):
            pkg_path = _stability_shadow(pkg_path)
    except Exception as e:
        log("[stability] 应用失败: %s" % e)'''
assert old in s
s = s.replace(old, new, 1)

# 3) recover 兜底：失败两次后自动开稳定模式 + 记录堆栈
old2 = '''    except Exception as e:
        log("[auto-recover] 失败：%s" % e)
        return False'''
new2 = '''    except Exception as e:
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
        return False'''
assert old2 in s
s = s.replace(old2, new2, 1)

# 4) 成功恢复后清零计数
old3 = '''        r = serve_start(pkg, device, engine=SERVE.get("engine"))
        log("[auto-recover] 重启结果：%s" % ("ok" if r.get("ok") else r.get("error")))'''
new3 = '''        r = serve_start(pkg, device, engine=SERVE.get("engine"))
        log("[auto-recover] 重启结果：%s" % ("ok" if r.get("ok") else r.get("error")))
        if r.get("ok"):
            with SERVE_LOCK:
                SERVE["recover_fail"] = 0'''
assert old3 in s
s = s.replace(old3, new3, 1)

# 5) 状态里识别 DATA_LOSS 并给出人话错误
old4 = '''def serve_log_tail(n=300):'''
new4 = '''DATA_LOSS_MARK = "DATA_LOSS"


def serve_data_loss():
    """最近一次 serve 日志里是否有 GPU 驱动 DATA_LOSS。"""
    try:
        t = serve_log_tail(80) or ""
        return DATA_LOSS_MARK in t or "kernel_queue_refresh_status" in t
    except Exception:
        return False


def serve_log_tail(n=300):'''
assert old4 in s
s = s.replace(old4, new4, 1)

p.write_text(s, "utf-8")
print("patched", len(s))
