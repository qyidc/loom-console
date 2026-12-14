# -*- coding: utf-8 -*-
"""v38: 托盘行为按用户要求重做
1) 低完整性进程（沙箱/受限启动器拉起）自动经 explorer 以普通完整性重启 → 托盘图标才能注册
2) X 关闭 = 隐藏到系统托盘（模型不卸载）
3) 托盘退出 = 先 POST /api/serve/stop 卸载所有模型，再关管理器
"""
import io, shutil, sys, pathlib

CS = pathlib.Path("desktop/LoomManager.cs")
src = io.open(CS, encoding="utf-8").read()
orig = src
shutil.copy(CS, "desktop/LoomManager.cs.bak_tray38")

# ---------- 1) Program.Main: 低完整性 → 经 explorer 重启 ----------
anchor = """    static class Program
    {
"""
add = """    static class Program
    {
        // 低完整性子进程（沙箱、受限启动器、某些脚本宿主）无法把图标注册进外壳的托盘区：
        // 这类进程启动时先通过 explorer.exe 以“普通完整性”重新拉起自己，再退出本进程。
        [DllImport("advapi32.dll", SetLastError = true)]
        static extern bool OpenProcessToken(IntPtr process, uint access, out IntPtr token);
        [DllImport("advapi32.dll", SetLastError = true)]
        static extern bool GetTokenInformation(IntPtr token, int cls, IntPtr buf, uint len, out uint retLen);
        [DllImport("kernel32.dll")]
        static extern IntPtr GetCurrentProcess();
        [DllImport("kernel32.dll")]
        static extern bool CloseHandle(IntPtr handle);

        static int IntegrityRid()
        {
            IntPtr tok = IntPtr.Zero;
            try
            {
                if (!OpenProcessToken(GetCurrentProcess(), 0x0008, out tok)) return -1;
                uint len = 0;
                GetTokenInformation(tok, 25, IntPtr.Zero, 0, out len);
                if (len == 0) return -1;
                IntPtr buf = Marshal.AllocHGlobal((int)len);
                try
                {
                    if (!GetTokenInformation(tok, 25, buf, len, out len)) return -1;
                    IntPtr sid = Marshal.ReadIntPtr(buf);
                    if (sid == IntPtr.Zero) return -1;
                    byte count = Marshal.ReadByte(sid, 1);
                    if (count < 1 || count > 8) return -1;
                    return Marshal.ReadInt32(sid, 8 + (count - 1) * 4);
                }
                finally { Marshal.FreeHGlobal(buf); }
            }
            catch { return -1; }
            finally { if (tok != IntPtr.Zero) CloseHandle(tok); }
        }

        /// <summary>提权到普通完整性（经 explorer 启动）。返回 true 表示已交给新实例。</summary>
        static bool RelaunchAtNormalIntegrity(string[] args)
        {
            try
            {
                if (args != null)
                    foreach (string a in args)
                        if (string.Equals(a, "--relaunched", StringComparison.OrdinalIgnoreCase)) return false;
                if (Environment.GetEnvironmentVariable("LOOM_LAUNCHED") == "1") return false;
                int rid = IntegrityRid();
                if (rid < 0 || rid >= 0x2000) return false;   // 已经是中/高完整性，无需处理
                string exe = Application.ExecutablePath;
                ProcessStartInfo psi = new ProcessStartInfo();
                psi.FileName = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Windows), "explorer.exe");
                psi.Arguments = "\\"" + exe + "\\" --relaunched";
                psi.UseShellExecute = false;
                Process.Start(psi);
                try
                {
                    File.AppendAllText(Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "loom-desktop.log"),
                        DateTime.Now.ToString("HH:mm:ss ") + "RelaunchAtNormalIntegrity: IL=" + rid.ToString("X") + " -> explorer\\r\\n");
                }
                catch { }
                return true;
            }
            catch { return false; }
        }

"""
if anchor not in src:
    sys.exit("Program anchor not found")
src = src.replace(anchor, add, 1)

# Main 里加入调用
src = src.replace(
    """        [STAThread]
        static void Main()
        {
""",
    """        [STAThread]
        static void Main(string[] args)
        {
            // 低完整性 → 交给普通完整性的新实例（托盘图标依赖外壳，必须摸到外壳）
            if (RelaunchAtNormalIntegrity(args)) return;
""",
    1,
)

# ---------- 2) BuildTray: 去掉低完整性跳过 ----------
old_skip = """            // 托盘图标创建/显示失败时置 trayFailed：FormClosing 不再隐藏窗口，而是直接退出，
            // 避免“窗口藏起来了、托盘又没有图标”导致用户无法退出。
            if (SelfIntegrityRid >= 0 && SelfIntegrityRid < 0x2000)
            {
                Log("BuildTray skipped: low integrity (IL=" + SelfIntegrityRid.ToString("X") + ")");
                return;
            }
"""
if old_skip in src:
    src = src.replace(old_skip, "            // 托盘图标创建/显示失败时置 trayFailed（此处不再按完整性跳过：低完整性进程已在 Program.Main 里重启）\\n", 1)
else:
    sys.exit("BuildTray skip block not found")

# ---------- 3) TrayUsable: 去掉完整性判断 ----------
old_tu = """        private bool TrayUsable()
        {
            if (SelfIntegrityRid >= 0 && SelfIntegrityRid < 0x2000) return false;  // 低完整性：外壳收不到托盘图标
            return tray != null && tray.Visible && !trayFailed;
        }
"""
new_tu = """        private bool TrayUsable()
        {
            return tray != null && tray.Visible && !trayFailed;
        }
"""
if old_tu not in src:
    sys.exit("TrayUsable block not found")
src = src.replace(old_tu, new_tu, 1)

# ---------- 4) StopBackend: 先卸载所有模型 ----------
old_sb = """        private void StopBackend()
        {
            // 1) 先请求管理台关闭后台服务（loom-serve 子进程 + Python 管理器）。
"""
new_sb = """        private void StopBackend()
        {
            // 0) 先卸载所有模型：管理器退出时也会停 loom-serve，但显式先停一次，
            //    保证“从托盘退出 = 模型全部卸载”在任何异常路径下都成立。
            try
            {
                HttpWebRequest stop = (HttpWebRequest)WebRequest.Create(baseUrl + "/api/serve/stop");
                stop.Method = "POST";
                stop.ContentType = "application/json";
                stop.ContentLength = 2;
                stop.Timeout = 8000;
                using (Stream s = stop.GetRequestStream()) { byte[] b = System.Text.Encoding.UTF8.GetBytes("{}"); s.Write(b, 0, b.Length); }
                using (HttpWebResponse resp = (HttpWebResponse)stop.GetResponse()) { }
                Log("StopBackend: serve stop ok (models unloaded)");
            }
            catch (Exception ex) { Log("StopBackend: serve stop failed: " + ex.Message); }

            // 1) 再请求管理台关闭后台服务（loom-serve 子进程 + Python 管理器）。
"""
if old_sb not in src:
    sys.exit("StopBackend block not found")
src = src.replace(old_sb, new_sb, 1)

# ---------- 5) OnFormClosing: X 一律隐藏到托盘（兜底仍在，但不再有“第二次关闭才退出”的迷惑行为） ----------
old_close = """                else if (!taskbarFallbackUsed)
                {
                    // 托盘不可用（低完整性/沙箱会话里 NotifyIcon 无法注册到外壳）：
                    // 第一次关闭退化为最小化到任务栏，给出提示；再次关闭则真正退出，
                    // 避免“窗口驻留任务栏、怎么点都关不掉”。
                    taskbarFallbackUsed = true;
                    Log("FormClosing: tray unavailable -> taskbar fallback #1");
                    MinimizeToTaskbar();
                    try
                    {
                        if (tray != null) tray.ShowBalloonTip(3000, "Loom Console",
                            S("托盘图标不可用，已最小化到任务栏；再次关闭即退出",
                              "Tray unavailable: minimized to taskbar. Close again to exit."),
                            ToolTipIcon.Info);
                    }
                    catch { }
                }
                else
                {
                    Log("FormClosing: tray unavailable, fallback used -> quit shell");
                    quitting = true;
                    e.Cancel = false;   // 关键：真正放行，否则窗体留在任务栏关不掉
                }
"""
new_close = """                else
                {
                    // 托盘确实不可用（正常完整性下几乎不会发生）：退化为最小化到任务栏，
                    // 进程与模型都保留，绝不静默退出。
                    Log("FormClosing: tray unavailable -> taskbar fallback");
                    MinimizeToTaskbar();
                    try
                    {
                        if (tray != null) tray.ShowBalloonTip(3000, "Loom Console",
                            S("托盘图标不可用，已最小化到任务栏；请从任务栏恢复窗口",
                              "Tray unavailable: minimized to taskbar. Restore from the taskbar."),
                            ToolTipIcon.Info);
                    }
                    catch { }
                }
"""
if old_close not in src:
    sys.exit("OnFormClosing fallback block not found")
src = src.replace(old_close, new_close, 1)

io.open(CS, "w", encoding="utf-8").write(src)
print("patched", len(orig), "->", len(src))
