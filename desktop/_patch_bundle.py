# -*- coding: utf-8 -*-
"""让外壳优先使用安装目录自带的 app\\server.py 与 python\\python.exe（独立安装包）。"""
import io, re, sys

p = r"C:\ai\loom-gui\desktop\LoomManager.cs"
s = io.open(p, encoding="utf-8-sig").read()
orig = s

# 1) 字段
if "private string bundledPython" not in s:
    s = s.replace(
        "        private string baseUrl;\r\n        private static string logRoot;",
        "        private string baseUrl;\r\n        private string bundledPython;\r\n        private static string logRoot;")

# 2) 构造：优先固定安装目录
anchor = "            logRoot = File.Exists(Path.Combine(appDir, \"server.py\")) ? appDir : AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\\\');"
if "bundledApp" not in s:
    ins = anchor + "\r\n" + "\r\n".join([
        "            // 独立安装包：优先使用安装目录自带的 app\\\\server.py 与 python\\\\python.exe",
        "            try",
        "            {",
        "                string exeDir = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\\\');",
        "                string bundledApp = Path.Combine(Path.Combine(exeDir, \"app\"), \"server.py\");",
        "                if (File.Exists(bundledApp))",
        "                {",
        "                    appDir = Path.Combine(exeDir, \"app\");",
        "                    string py = Path.Combine(Path.Combine(exeDir, \"python\"), \"python.exe\");",
        "                    if (File.Exists(py)) bundledPython = py;",
        "                }",
        "                logRoot = Path.Combine(exeDir, \"data\");",
        "                if (!Directory.Exists(logRoot)) logRoot = appDir;",
        "            }",
        "            catch { }",
    ])
    s = s.replace(anchor, ins)

# 3) EnsureServer 使用自带 python
s = s.replace(
    "            string python = ResolvePython(true);",
    "            string python = bundledPython ?? ResolvePython(true);")

# 4) 任务计划参数加 -u（无缓冲，日志即时）
s = s.replace(
    '"$arg = \'\\\"\' + $srv + \'\\\"\'\\r\\n" +',
    '"$arg = \'-u \\\"\' + $srv + \'\\\"\'\\r\\n" +')

# 5) 提示文案不再写死 C:\ai\loom-gui
s = s.replace("请确认 C:\\\\ai\\\\loom-gui\\\\server.py 存在且已安装 Python", "请确认 server.py 存在且已安装 Python")
s = s.replace("请查看 loom-gui 目录下手动运行 server.py 的输出。", "请查看安装目录下手动运行 server.py 的输出。")
s = s.replace("Run server.py manually in the loom-gui folder to see its output.", "Run server.py manually in the install folder to see its output.")

if s == orig:
    print("NO CHANGE")
else:
    io.open(p, "w", encoding="utf-8-sig", newline="").write(s)
    print("patched bytes:", len(s))
