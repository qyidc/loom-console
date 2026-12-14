# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 qyidc
# -*- coding: utf-8 -*-
"""loom-gui 冒烟测试：验证管理器关键端点与一次真实对话。

用法：
    python smoke_test.py                 # 默认 http://127.0.0.1:8788
    python smoke_test.py --base http://127.0.0.1:8788
    python smoke_test.py --no-chat       # 跳过对话（引擎未启动时）

退出码：0 全部通过；1 有失败项；2 管理器不可达。
"""
import argparse
import json
import sys
import urllib.error
import urllib.request

TIMEOUT = 20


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


def check(results, name, fn):
    try:
        ok, detail = fn()
    except Exception as e:  # noqa: BLE001
        ok, detail = False, "%s: %s" % (type(e).__name__, e)
    results.append((name, ok, detail))
    print(("PASS  " if ok else "FAIL  ") + name + ("  · " + detail if detail else ""))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8788")
    ap.add_argument("--no-chat", action="store_true")
    a = ap.parse_args()
    base = a.base.rstrip("/")
    results = []

    code, _ = http("GET", base + "/api/version")
    if code != 200:
        print("管理器不可达: %s/api/version -> HTTP %s" % (base, code))
        return 2

    def get_json(path, key=None, need=None):
        def fn():
            code, text = http("GET", base + path)
            if code != 200:
                return False, "HTTP %s %s" % (code, text[:120])
            data = json.loads(text)
            if key is not None and key not in data:
                return False, "缺少字段 %s" % key
            if need:
                for item in need:
                    if item not in text:
                        return False, "内容缺少 %s" % item
            return True, ""
        return fn

    # ---- 静态页面与基础接口
    def page():
        code, text = http("GET", base + "/")
        return (code == 200 and "<html" in text.lower()), "HTTP %s, %d 字节" % (code, len(text))

    check(results, "GET / 静态页", page)
    for name, path in [
        ("版本", "/api/version"),
        ("设备与硬件", "/api/devices"),
        ("模型包列表", "/api/packages"),
        ("指标", "/api/metrics"),
        ("引擎状态", "/api/serve/status"),
        ("API 信息", "/api/api-info"),
        ("本机 GGUF", "/api/models/gguf-files"),
        ("模板包", "/api/models/templates"),
        ("Loom 运行时", "/api/loom/status"),
        ("配置", "/api/config"),
    ]:
        check(results, "GET " + path + "（%s）" % name, get_json(path, "ok"))

    # ---- 引擎状态一致性
    def status_shape():
        code, text = http("GET", base + "/api/serve/status")
        data = json.loads(text).get("data") or {}
        for k in ("phase", "port", "models"):
            if k not in data:
                return False, "缺少 %s" % k
        return True, "phase=%s models=%d" % (
            data.get("phase"), len(data.get("models") or []))

    check(results, "引擎状态字段完整", status_shape)

    # ---- 一次真实对话（引擎 running 时）
    if not a.no_chat:
        def chat():
            code, text = http("GET", base + "/api/serve/status")
            st = (json.loads(text).get("data") or {})
            models = st.get("models") or []
            if st.get("phase") != "running" or not models:
                return True, "跳过：引擎未运行（%s）" % st.get("phase")
            not_ready = [m.get("id") for m in models if (m.get("registration") or "") != "ready"]
            if not_ready:
                return True, "跳过：模型仍在准备（%s）" % ",".join(not_ready)
            mid = models[0].get("id")
            code, body = http("POST", base + "/v1/chat/completions", {
                "model": mid,
                "messages": [{"role": "user", "content": "回答一个字：好"}],
                "max_tokens": 16,
                "stream": False,
            }, timeout=120)
            if code != 200:
                return False, "HTTP %s %s" % (code, body[:200])
            data = json.loads(body)
            msg = (data.get("choices") or [{}])[0].get("message") or {}
            has = bool((msg.get("content") or "").strip() or (msg.get("reasoning_content") or "").strip())
            return has, "model=%s finish=%s" % (mid, (data.get("choices") or [{}])[0].get("finish_reason"))
        check(results, "对话（%s）" % "实测", chat)

    bad = [r for r in results if not r[1]]
    print("\n合计 %d 项，通过 %d，失败 %d" % (len(results), len(results) - len(bad), len(bad)))
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
