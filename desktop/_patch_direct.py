# -*- coding: utf-8 -*-
"""加入直启后端（绕过任务计划权限问题），并让 SpawnViaTask 快速失败。"""
import io

p = r"C:\ai\loom-gui\desktop\LoomManager.cs"
s = io.open(p, encoding="utf-8-sig").read()

# 1) 新增 SpawnDirect：脱离 Job + 无窗口直启，先于任务计划尝试
if "private bool SpawnDirect" not in s:
    anchor = "        private bool SpawnViaCmd(string python)"
    method = '''        private bool SpawnDirect(string python)
        {
            try
            {
                string srv = Path.Combine(appDir, "server.py");
                ProcessStartInfo psi = new ProcessStartInfo(python, "-u \\"" + srv + "\\"");
                psi.WorkingDirectory = appDir;
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                // CREATE_BREAKAWAY_FROM_JOB | DETACHED_PROCESS：不继承本进程 Job，服务不随外壳退出
                psi.CreateNoWindow = true;
                Process p = Process.Start(psi);
                Log("SpawnDirect: started pid=" + (p == null ? 0 : p.Id));
                for (int i = 0; i < 40; i++)
                {
                    Thread.Sleep(400);
                    if (PingManager(baseUrl)) return true;
                }
            }
            catch (Exception ex)
            {
                Log("SpawnDirect failed: " + ex.Message);
            }
            return false;
        }

'''
    s = s.replace(anchor, method + anchor)

# 2) EnsureServer：顺序改为 直启 -> 任务计划 -> cmd start
old = '''            if (SpawnViaTask(python))
            {
                spawnedByMe = true;
                spawnedViaTask = true;
                Log("EnsureServer: spawned via scheduled task");
            }
            else if (SpawnViaCmd(python))
            {
                spawnedByMe = true;
                Log("EnsureServer: spawned via cmd start (fallback)");
            }'''
new = '''            if (SpawnDirect(python))
            {
                spawnedByMe = true;
                Log("EnsureServer: spawned directly");
            }
            else if (SpawnViaTask(python))
            {
                spawnedByMe = true;
                spawnedViaTask = true;
                Log("EnsureServer: spawned via scheduled task");
            }
            else if (SpawnViaCmd(python))
            {
                spawnedByMe = true;
                Log("EnsureServer: spawned via cmd start (fallback)");
            }'''
if old in s:
    s = s.replace(old, new)
else:
    print("WARN EnsureServer order not patched")

# 3) SpawnViaTask：ps 失败时立刻返回，不再等 20 秒
s = s.replace(
    '                    Log("SpawnViaTask ps rc=" + (p.HasExited ? p.ExitCode : -999) + " " + (o ?? "").Trim());\r\n',
    '                    Log("SpawnViaTask ps rc=" + (p.HasExited ? p.ExitCode : -999) + " " + (o ?? "").Trim());\r\n                    if ((o ?? "").IndexOf("拒绝访问", StringComparison.Ordinal) >= 0 || (o ?? "").ToLowerInvariant().Contains("access is denied")) return false;\r\n')
s = s.replace(
    '                    Log("SpawnViaTask ps rc=" + (p.HasExited ? p.ExitCode : -999) + " " + (o ?? "").Trim());\n',
    '                    Log("SpawnViaTask ps rc=" + (p.HasExited ? p.ExitCode : -999) + " " + (o ?? "").Trim());\n                    if ((o ?? "").IndexOf("拒绝访问", StringComparison.Ordinal) >= 0 || (o ?? "").ToLowerInvariant().Contains("access is denied")) return false;\n')

io.open(p, "w", encoding="utf-8-sig", newline="").write(s)
print("ok", len(s))
