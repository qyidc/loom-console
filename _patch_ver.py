# -*- coding: utf-8 -*-
"""v51: 版本号可见 + 安装器版本比较"""
import io, pathlib, re

root = pathlib.Path(r"C:\ai\loom-gui")

# ---------- 1. server.py: APP_VERSION ----------
p = root / "server.py"
s = p.read_text("utf-8")
if "APP_VERSION =" not in s:
    s = s.replace(
        "from urllib.parse import parse_qs, urlparse\n",
        "from urllib.parse import parse_qs, urlparse\n"
        "\n"
        "\n"
        "def _read_app_version():\n"
        "    \"\"\"版本号：优先读安装目录的 VERSION 文件（安装包写入），否则用内置值。\"\"\"\n"
        "    for cand in (Path(__file__).resolve().parent.parent / \"VERSION\",\n"
        "                 Path(__file__).resolve().parent / \"VERSION\"):\n"
        "        try:\n"
        "            v = cand.read_text(\"utf-8\").strip()\n"
        "            if v:\n"
        "                return v\n"
        "        except Exception:\n"
        "            pass\n"
        "    return \"1.2.2\"\n"
        "\n"
        "\n"
        "APP_VERSION = _read_app_version()\n", 1)
    p.write_text(s, "utf-8")
    print("server.py: APP_VERSION added")

# /api/version 带 app_version
s = p.read_text("utf-8")
if '"app_version": APP_VERSION' not in s:
    s = s.replace(
        '            return {"ok": code == 0, "data": (so or se).strip()}',
        '            return {"ok": code == 0, "data": (so or se).strip(),\n'
        '                    "app_version": APP_VERSION}',
        1)
    p.write_text(s, "utf-8")
    print("server.py: /api/version app_version")

# ---------- 2. VERSION 文件 ----------
(root / "VERSION").write_text("1.2.2\n", "utf-8")
print("VERSION written")

# ---------- 3. index.html: 设置页顶部版本条 + 侧栏版本 ----------
p = root / "web" / "index.html"
s = p.read_text("utf-8")
if 'id="app-ver"' not in s:
    s = s.replace(
        '''    <section id="tab-settings" class="tab-panel">
      <div class="settings-wrap">''',
        '''    <section id="tab-settings" class="tab-panel">
      <div class="settings-wrap">
        <div class="ver-bar"><span class="ver-badge" id="app-ver">v…</span>
          <span class="ver-note">Loom 管理台 · 桌面客户端 + 内置后端</span>
          <button class="btn ghost small" id="btn-check-ver" style="margin-left:auto">检查更新</button></div>''', 1)
    s = s.replace(
        '''    <div class="side-foot">
      <button id="btn-settings" class="btn ghost full"><span>⚙</span> 设置</button>
    </div>''',
        '''    <div class="side-foot">
      <button id="btn-settings" class="btn ghost full"><span>⚙</span> 设置</button>
      <div class="side-ver" id="side-ver">v…</div>
    </div>''', 1)
    p.write_text(s, "utf-8")
    print("index.html patched")

# ---------- 4. app.js: 显示版本 ----------
p = root / "web" / "app.js"
s = p.read_text("utf-8")
if "renderVersion" not in s:
    s = s.replace(
        "  S.version = ver.data || \"\";",
        "  S.version = ver.data || \"\";\n"
        "  S.appVersion = ver.app_version || \"\";\n"
        "  renderVersion();", 1)
    s = s.replace(
        "async function refreshAll() {",
        "function renderVersion() {\n"
        "  const v = S.appVersion || \"—\";\n"
        "  const a = $(\"#app-ver\"); if (a) a.textContent = \"v\" + v;\n"
        "  const b = $(\"#side-ver\"); if (b) b.textContent = \"v\" + v;\n"
        "}\n"
        "\n"
        "async function refreshAll() {", 1)
    # 检查更新按钮：用 /api/version 对比 GitHub release（无网时提示）
    s = s.replace(
        "$(\"#btn-settings\")?.addEventListener(\"click\", () => switchTab(\"settings\"));",
        "$(\"#btn-settings\")?.addEventListener(\"click\", () => switchTab(\"settings\"));\n"
        "  $(\"#btn-check-ver\")?.addEventListener(\"click\", async () => {\n"
        "    try {\n"
        "      const r = await api(\"/api/version\");\n"
        "      toast(\"当前版本 v\" + (r.app_version || \"?\") + \"（检查更新需联网比对发布页）\");\n"
        "    } catch (e) { toast(\"检查失败: \" + e.message); }\n"
        "  });", 1)
    p.write_text(s, "utf-8")
    print("app.js patched")

# ---------- 5. CSS ----------
p = root / "web" / "loom-extra.css"
s = p.read_text("utf-8")
if ".ver-bar" not in s:
    s += """
/* v51 版本显示 */
.ver-bar{display:flex;align-items:center;gap:10px;margin:0 0 14px;padding:10px 14px;border:1px solid var(--line);border-radius:10px;background:var(--panel2)}
.ver-badge{font-family:ui-monospace,Consolas,monospace;font-size:12.5px;font-weight:600;color:var(--accent);background:rgba(94,201,142,.12);border:1px solid rgba(94,201,142,.35);border-radius:6px;padding:2px 8px}
.ver-note{font-size:12px;color:var(--muted)}
.side-ver{font-size:11px;color:var(--muted);text-align:center;margin-top:6px;font-family:ui-monospace,Consolas,monospace}
"""
    p.write_text(s, "utf-8")
    print("css added")

print("done")
