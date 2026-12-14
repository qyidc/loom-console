# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 qyidc
# -*- coding: utf-8 -*-
"""loom-gui 全链路冒烟测试（覆盖 导入 → 生成算子 → 加载 → 对话 → 卸载）。

用法：
    python smoke_full.py                     # 默认 http://127.0.0.1:8788
    python smoke_full.py --base http://127.0.0.1:8788 --gguf <小模型.gguf>
    python smoke_full.py --keep              # 保留测试包（默认清理）

退出码：0 全通过；1 有失败；2 管理器不可达。
"""
import argparse
import json
import sys
import time
import urllib.error
import urllib.request

TIMEOUT = 30
SMOKE_ROOT = "smoke-test"


def http(method, url, body=None, timeout=TIMEOUT):
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:  # noqa: BLE001
        return 0, "%s: %s" % (type(e).__name__, e)


def jget(base, path):
    code, text = http("GET", base + path)
    if code != 200:
        raise RuntimeError("HTTP %s %s" % (code, text[:120]))
    return json.loads(text)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8788")
    ap.add_argument("--gguf", default=None, help="用于导入测试的小 GGUF（默认自动挑 <1GB 的一个）")
    ap.add_argument("--keep", action="store_true")
    a = ap.parse_args()
    base = a.base.rstrip("/")
    results = []
    created = []

    def check(name, fn):
        try:
            ok, detail = fn()
        except Exception as e:  # noqa: BLE001
            ok, detail = False, "%s: %s" % (type(e).__name__, e)
        results.append((name, ok, detail))
        print(("PASS  " if ok else "FAIL  ") + name + ("  · " + detail if detail else ""))
        return ok

    code, _ = http("GET", base + "/api/version")
    if code != 200:
        print("管理器不可达: %s/api/version -> HTTP %s" % (base, code))
        return 2

    # ---------- 1. 基础接口
    for path in ["/", "/api/version", "/api/devices", "/api/packages", "/api/metrics",
                 "/api/serve/status", "/api/api-info", "/api/models/gguf-files",
                 "/api/models/templates", "/api/loom/status", "/api/config",
                 "/api/components", "/api/engine/dashboard", "/api/engines"]:
        def _basic(p=path):
            c, t = http("GET", base + p)
            return c == 200 and len(t) > 0, "HTTP %s %d 字节" % (c, len(t))
        check("GET " + path, _basic)

    # ---------- 2. 导入（目录形式 + 文件形式）
    gguFs = (jget(base, "/api/models/gguf-files").get("data") or [])
    gguf = a.gguf
    if not gguf:
        small = [f for f in gguFs if 0 < (f.get("size") or 0) < 1.2e9 and "mmproj" not in f["path"].lower()]
        small.sort(key=lambda f: f.get("size") or 0)
        gguf = small[0]["path"] if small else None

    def imp_dir():
        if not gguf:
            return False, "没有可用于冒烟的小 GGUF"
        c, t = http("POST", base + "/api/models/import",
                    {"path": str(gguf).rsplit("\\", 1)[0], "name": SMOKE_ROOT + "-dir"})
        d = json.loads(t)
        ok = c == 200 and d.get("ok")
        if ok:
            created.append(d.get("dir"))
        return ok, (d.get("dir") or d.get("error") or "")[:160]

    def imp_file():
        if not gguf:
            return False, "没有可用于冒烟的小 GGUF"
        c, t = http("POST", base + "/api/models/import", {"path": gguf, "name": SMOKE_ROOT + "-file"})
        d = json.loads(t)
        ok = c == 200 and d.get("ok")
        if ok:
            created.append(d.get("dir"))
        return ok, (d.get("dir") or d.get("error") or "")[:160]

    def imp_dup():
        """同路径再导入一次：不应硬失败（自动 -importN 或原地复用）。"""
        if not gguf:
            return False, "没有可用于冒烟的小 GGUF"
        c, t = http("POST", base + "/api/models/import", {"path": gguf, "name": SMOKE_ROOT + "-file"})
        d = json.loads(t)
        ok = c == 200 and d.get("ok")
        if ok:
            created.append(d.get("dir"))
        return ok, (d.get("dir") or d.get("error") or "")[:160]

    def eng_loom():
        d = jget(base, "/api/engines").get("data") or {}
        e = (d.get("engines") or {}).get("loom") or {}
        return bool(e.get("ready")), "loom: %s" % (e.get("version_text") or e.get("dir") or "未安装")
    check("Loom 引擎可用", eng_loom)
    check("导入（目录路径）", imp_dir)
    check("导入（文件路径）", imp_file)
    check("重复导入不报错", imp_dup)

    # ---------- 3. 从 GGUF 生成算子包（量化不匹配时允许 force）
    def gen():
        if not gguf:
            return False, "没有可用于冒烟的小 GGUF"
        c, t = http("POST", base + "/api/models/generate",
                    {"path": gguf, "name": SMOKE_ROOT + "-gen", "force": True}, timeout=300)
        d = json.loads(t)
        ok = c == 200 and d.get("ok")
        if ok:
            created.append(d.get("dir"))
        return ok, ((d.get("dir") or d.get("error") or "") + " | warns=%d" % len(d.get("warnings") or []))[:200]

    def gen_shape():
        dirs = [d for d in created if d and "gen" in str(d)]
        if not dirs:
            return False, "没有生成目录可检查"
        import os
        p = os.path.join(dirs[-1], "model.json")
        if not os.path.isfile(p):
            return False, "缺 model.json"
        mj = json.load(open(p, encoding="utf-8"))
        if not isinstance(mj.get("services"), dict) or not mj.get("presets"):
            return False, "缺 services/presets"
        ex = (mj["presets"].get("chat") or {}).get("execution") or {}
        files_ = [f["path"] for f in mj["variants"]["gguf"]["services"]["chat"]["parameters"]["model"]["files"]]
        return True, "ctx=%s draft=%s files=%d" % (ex.get("context_capacity"), ex.get("draft_depth"), len(files_))

    check("生成算子包（force）", gen)
    check("生成结果结构完整", gen_shape)

    # ---------- 4. 加载 → 对话 → 卸载（用已验证可用的 4B 包，若存在）
    pkgs = (jget(base, "/api/packages").get("data") or [])
    loadable = [p for p in pkgs
                if p.get("has_model_json") and p.get("has_program") and p.get("has_weights")
                and not str(p.get("id", "")).startswith(SMOKE_ROOT)
                and not str(p.get("name", "")).startswith("smoke")]
    loadable.sort(key=lambda p: p.get("weights_bytes") or 0)
    target = loadable[0] if loadable else None
    was_running = (jget(base, "/api/serve/status").get("data") or {}).get("phase") == "running"

    def unload_first():
        c, _ = http("POST", base + "/api/serve/stop", {}, timeout=60)
        for _ in range(20):
            st = (jget(base, "/api/serve/status").get("data") or {})
            if st.get("phase") != "running":
                return True, "phase=%s" % st.get("phase")
            time.sleep(1)
        return False, "卸载超时"

    def load_model():
        if not target:
            return False, "没有可加载的模型包"
        c, t = http("POST", base + "/api/serve/start", {"package": target["path"]}, timeout=200)
        d = json.loads(t)
        if not (c == 200 and d.get("ok")):
            return False, (d.get("error") or t)[:200]
        return True, "pkg=%s" % target.get("name")

    def wait_ready():
        if not target:
            return False, "没有可加载的模型包"
        for _ in range(120):
            st = (jget(base, "/api/serve/status").get("data") or {})
            if st.get("phase") == "failed":
                return False, "失败: %s" % (st.get("error") or "")[:200]
            ms = st.get("models") or []
            if ms and all((m.get("registration") or "") == "ready" for m in ms):
                return True, "ready %s ctx=%s" % ([m.get("id") for m in ms], st.get("context"))
            time.sleep(2)
        return False, "等待 ready 超时"

    def dashboard_live():
        d = jget(base, "/api/engine/dashboard")
        ms = d.get("models") or []
        ok = bool(d.get("running")) and bool(ms)
        return ok, "running=%s models=%s" % (d.get("running"), [m.get("id") for m in ms])

    def chat():
        st = (jget(base, "/api/serve/status").get("data") or {})
        ms = st.get("models") or []
        if not ms:
            return False, "引擎里没有模型"
        mid = ms[0].get("id")
        c, body = http("POST", base + "/v1/chat/completions", {
            "model": mid,
            "messages": [{"role": "user", "content": "只回答一个字：好"}],
            "max_tokens": 24, "stream": False}, timeout=180)
        if c != 200:
            return False, "HTTP %s %s" % (c, body[:160])
        d = json.loads(body)
        msg = (d.get("choices") or [{}])[0].get("message") or {}
        ok = bool((msg.get("content") or "").strip() or (msg.get("reasoning_content") or "").strip())
        return ok, "finish=%s" % (d.get("choices") or [{}])[0].get("finish_reason")

    check("卸载（确保干净起点）", unload_first)
    check("加载模型", load_model)
    check("等待 ready", wait_ready)
    check("引擎看板（运行中）", dashboard_live)
    check("对话", chat)
    check("再次卸载", unload_first)

    # ---------- 5. 算子工作台：编译 / 运行
    def kernels_tpl():
        d = jget(base, "/api/models/templates").get("data") or []
        return len(d) > 0, "%d 个模板包" % len(d)

    CODE = ("kernel.def\n"
            "export(\"g_f\")\n"
            "@g_f(rows: index) {\n"
            "  %c = index.constant 1 : index\n"
            "}\n")

    def kb_compile():
        # 用工作台自带的 row_scale 模板（已验证可编译），输出到 out/
        rel = "templates/row_scale.loom"
        c, t = http("POST", base + "/api/kernels/compile",
                    {"path": rel, "target": "amdgpu:gfx1151", "format": "amdgpu-hsaco"}, timeout=180)
        d = json.loads(t)
        ok = c == 200 and d.get("ok") and (d.get("output_size") or 0) > 0
        return ok, "out=%s size=%s" % (d.get("output"), d.get("output_size"))

    check("算子模板列表", kernels_tpl)
    check("算子编译（gfx1151）", kb_compile)

    # ---------- 6. 仓库检索 / 组件
    def repo_search():
        from urllib.parse import quote
        c, t = http("GET", "%s/api/repos/search?repo=hf&q=%s" % (base, quote("Qwen3.5-4B-GGUF")), timeout=60)
        d = json.loads(t)
        return bool(c == 200 and d.get("data")), "%d 条结果" % len(d.get("data") or [])

    def files_of_repo():
        from urllib.parse import quote
        c, t = http("GET", "%s/api/repos/files?repo=hf&name=%s" % (base, quote("unsloth/Qwen3.5-4B-GGUF")), timeout=60)
        d = json.loads(t)
        gg = [f for f in d.get("data") or [] if str(f.get("path", "")).lower().endswith(".gguf")]
        return len(gg) > 0, "%d 个 gguf 文件" % len(gg)

    check("仓库检索（HF）", repo_search)
    check("仓库文件列表", files_of_repo)

    # ---------- 7. 清理测试包
    def cleanup():
        if a.keep:
            return True, "保留（--keep）"
        fails = []
        for d in dict.fromkeys([c for c in created if c]):
            if not d:
                continue
            c, t = http("POST", base + "/api/models/delete", {"path": d}, timeout=120)
            if not (c == 200 and json.loads(t).get("ok")):
                fails.append(str(d))
        return not fails, "删除 %d 个测试包%s" % (len(created) - len(fails), ("，失败: " + ",".join(fails)) if fails else "")

    check("清理测试包", cleanup)

    bad = [r for r in results if not r[1]]
    print("\n合计 %d 项，通过 %d，失败 %d" % (len(results), len(results) - len(bad), len(bad)))
    for n, ok, d in bad:
        print("  ✗ %s  · %s" % (n, d))
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
