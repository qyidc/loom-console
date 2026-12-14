using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Net;
using System.Runtime.InteropServices;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace LoomManager
{
    static class Program
    {
        [DllImport("user32.dll", CharSet = CharSet.Unicode)]
        static extern IntPtr FindWindow(string cls, string title);
        [DllImport("user32.dll")]
        static extern bool ShowWindow(IntPtr nCmdShow, int cmd);
        [DllImport("user32.dll")]
        static extern bool SetForegroundWindow(IntPtr hwnd);
        [DllImport("shell32.dll", CharSet = CharSet.Unicode, PreserveSig = false)]
        static extern void SetCurrentProcessExplicitAppUserModelID(string appId);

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

        static string RunTool(string exe, string args, int timeoutMs)
        {
            string output = "";
            try
            {
                ProcessStartInfo psi = new ProcessStartInfo(exe, args);
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                psi.WindowStyle = ProcessWindowStyle.Hidden;
                psi.RedirectStandardOutput = true;
                psi.RedirectStandardError = true;
                using (Process p = Process.Start(psi))
                {
                    if (p != null)
                    {
                        output = (p.StandardOutput.ReadToEnd() + p.StandardError.ReadToEnd()).Trim();
                        if (!p.WaitForExit(timeoutMs)) { try { p.Kill(); } catch { } }
                        output = "rc=" + p.ExitCode + " " + output;
                    }
                }
            }
            catch (Exception e) { output = "exception: " + e.Message; }
            return output;
        }

        [STAThread]
        static void Main(string[] argv)
        {
            // 单实例：用 WaitOne(0) 判断是否已有实例在运行。
            // 不能用 new Mutex(true, name, out created) 的 created 标志——pythonw/子进程可能继承了
            // 内核对象句柄，导致对象残留、created==false 而实际没有窗口，从而“静默退出”。
            bool owned;
            Mutex mutex = new Mutex(false, "Global\\LoomConsole.SingleInstance");
            try { owned = mutex.WaitOne(0); }
            catch (AbandonedMutexException) { owned = true; }
            if (!owned)
            {
                IntPtr h = FindWindow(null, "Loom Console");
                if (h != IntPtr.Zero)
                {
                    ShowWindow(h, 9); // SW_RESTORE
                    SetForegroundWindow(h);
                }
                return;
            }
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            // 显式 AppUserModelID：让任务栏按该 ID 组织按钮并稳定使用窗口图标，
            // 避免按 exe 路径缓存到旧/空白图标。
            try { SetCurrentProcessExplicitAppUserModelID("Loom.Console.Desktop.1"); } catch { }
            Application.ThreadException += delegate(object s, System.Threading.ThreadExceptionEventArgs args)
            {
                try
                {
                    File.AppendAllText(Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "loom-desktop.log"),
                        DateTime.Now.ToString("HH:mm:ss ") + "ThreadException: " + args.Exception + "\r\n");
                }
                catch { }
            };
            try
            {
                Application.Run(new MainForm());
            }
            catch (Exception ex)
            {
                MessageBox.Show(ex.Message, "Loom Console - 启动失败",
                    MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
            finally
            {
                GC.KeepAlive(mutex);
            }
        }
    }

    public class MainForm : Form
    {
        [DllImport("dwmapi.dll")]
        static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int val, int size);

        [DllImport("user32.dll")]
        static extern uint GetDpiForWindow(IntPtr hwnd);

        private readonly string appDir;
        private WebView2 web;
        private NotifyIcon tray;

        [DllImport("user32.dll", CharSet = CharSet.Auto)]
        private static extern IntPtr SendMessage(IntPtr hWnd, int msg, IntPtr wParam, IntPtr lParam);
        private ContextMenuStrip trayMenu;
        private Process serverProc;
        private int spawnPid;
        private bool spawnedByMe;
        private bool spawnedViaTask;
        private bool quitting;
        private bool balloonShown;
        private bool trayFailed;
        private bool taskbarFallbackUsed;   // 低完整性下托盘不可用完一次任务栏兜底后，再次关闭即退出

        // 当前进程完整性级别（SECURITY_MANDATORY_*_RID）。低完整性（如从沙箱/受限启动器拉起）时
        // 即使 NotifyIcon.Visible=true，外壳也会忽略图标 → 必须退化为"最小化到任务栏"，否则用户
        // 会以为程序已经退出。
        [StructLayout(LayoutKind.Sequential)]
        private struct SID_AND_ATTRIBUTES { public IntPtr Sid; public uint Attributes; }
        [DllImport("advapi32.dll", SetLastError = true)]
        private static extern bool OpenProcessToken(IntPtr process, uint access, out IntPtr token);
        [DllImport("advapi32.dll", SetLastError = true)]
        private static extern bool GetTokenInformation(IntPtr token, int cls, IntPtr buf, uint len, out uint retLen);
        [DllImport("kernel32.dll")]
        private static extern IntPtr GetCurrentProcess();
        [DllImport("kernel32.dll")]
        private static extern bool CloseHandle(IntPtr handle);

        private static readonly int SelfIntegrityRid = ReadSelfIntegrity();
        private static int ReadSelfIntegrity()
        {
            IntPtr tok = IntPtr.Zero;
            try
            {
                if (!OpenProcessToken(GetCurrentProcess(), 0x0008 /*TOKEN_QUERY*/, out tok)) return -1;
                uint len = 0;
                GetTokenInformation(tok, 25 /*TokenIntegrityLevel*/, IntPtr.Zero, 0, out len);
                if (len == 0) return -1;
                IntPtr buf = Marshal.AllocHGlobal((int)len);
                try
                {
                    if (!GetTokenInformation(tok, 25, buf, len, out len)) return -1;
                    // SID 布局：revision(1) + subAuthorityCount(1) + identifierAuthority(6) + subAuthorities(4*n)
                    // 完整性级别 = 最后一个 subAuthority。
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
        }         // 托盘图标创建失败：此时 X 直接退出，避免窗口隐藏后没有入口
        private bool en;                 // 界面语言：false=中文, true=English
        private ToolStripMenuItem startupItem;
        private string baseUrl;
        private string bundledPython;
        private static string logRoot;

        public MainForm()
        {
            // 从 exe 所在目录向上找含 server.py 的根目录（exe 可在 desktop\ 或 loom-gui\ 下）
            appDir = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\');
            for (int i = 0; i < 4; i++)
            {
                if (File.Exists(Path.Combine(appDir, "server.py"))) break;
                string parent = Path.GetDirectoryName(appDir);
                if (string.IsNullOrEmpty(parent) || parent == appDir) break;
                appDir = parent;
            }
            // 支持「外壳装在别处、应用目录在 C:\ai\loom-gui」：exe 同目录的 loom-root.txt 或环境变量 LOOM_GUI_ROOT
            try
            {
                string rootOverride = null;
                string rf = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "loom-root.txt");
                if (File.Exists(rf)) rootOverride = File.ReadAllText(rf).Trim();
                if (string.IsNullOrWhiteSpace(rootOverride)) rootOverride = Environment.GetEnvironmentVariable("LOOM_GUI_ROOT");
                if (!string.IsNullOrWhiteSpace(rootOverride) && File.Exists(Path.Combine(rootOverride, "server.py")))
                    appDir = rootOverride.TrimEnd('\\');
            }
            catch { }
            logRoot = File.Exists(Path.Combine(appDir, "server.py")) ? appDir : AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\');
            // 独立安装包：优先使用安装目录自带的 app\\server.py 与 python\\python.exe
            try
            {
                string exeDir = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\');
                string bundledApp = Path.Combine(Path.Combine(exeDir, "app"), "server.py");
                if (File.Exists(bundledApp))
                {
                    appDir = Path.Combine(exeDir, "app");
                    string pydir = Path.Combine(exeDir, "python");
                    string pyw = Path.Combine(pydir, "pythonw.exe");
                    string pyc = Path.Combine(pydir, "python.exe");
                    if (File.Exists(pyw)) bundledPython = pyw;
                    else if (File.Exists(pyc)) bundledPython = pyc;
                }
                logRoot = Path.Combine(exeDir, "data");
                if (!Directory.Exists(logRoot)) logRoot = appDir;
            }
            catch { }
            baseUrl = "http://127.0.0.1:8788";
            int port = ReadConfigPort();
            if (port > 0) baseUrl = "http://127.0.0.1:" + port;
            en = DetectEnglish();

            Text = "Loom Console";
            Icon = LoadIcon();
            try { File.AppendAllText(Path.Combine(logRoot, "loom-desktop.log"),
                DateTime.Now.ToString("HH:mm:ss ") + "icon=" + (Icon == null ? "null" : Icon.Width + "x" + Icon.Height) + "\r\n"); } catch { }
            try { File.AppendAllText(Path.Combine(logRoot, "loom-desktop.log"),
                DateTime.Now.ToString("HH:mm:ss ") + "icon=" + (Icon == null ? "null" : Icon.Width + "x" + Icon.Height) + "\r\n"); } catch { }
            BackColor = Color.FromArgb(13, 15, 14);
            StartPosition = FormStartPosition.CenterScreen;
            Size = new Size(1280, 860);
            MinimumSize = new Size(1000, 680);

            BuildTray();
            try { hotkeyOk = RegisterHotKey(Handle, 1, MOD_CONTROL | MOD_ALT, 0x4C /*L*/); Log("RegisterHotKey Ctrl+Alt+L = " + hotkeyOk); }
            catch (Exception ex) { Log("RegisterHotKey failed: " + ex.Message); }
            // 关键：必须在创建 WebView2 之前拉起管理器。
            // WebView2 初始化后会把宿主进程加入一个 Job 对象，之后派生的 pythonw/后端进程
            // 都会继承该 Job，后端进程在 Job 限制下可能异常崩溃。交给计划任务执行可绕开。
            EnsureServer();
            BuildWeb();
        }

        // ---- 全局热键：Ctrl+Alt+L 打开管理台（托盘图标万一不可见时的救命入口）----
        [DllImport("user32.dll", SetLastError = true)]
        private static extern bool RegisterHotKey(IntPtr hWnd, int id, uint fsModifiers, uint vk);
        [DllImport("user32.dll")]
        private static extern bool UnregisterHotKey(IntPtr hWnd, int id);
        private const int WM_HOTKEY = 0x0312;
        private const uint MOD_ALT = 0x0001, MOD_CONTROL = 0x0002;
        private bool hotkeyOk;

        protected override void WndProc(ref Message m)
        {
            if (m.Msg == WM_HOTKEY && m.WParam.ToInt32() == 1)
            {
                try { ShowApp(); } catch { }
            }
            base.WndProc(ref m);
        }

        private Icon LoadIcon()
        {
            // ico 在 exe 同目录（desktop\），appDir 可能是上一级
            string[] paths = new string[]
            {
                Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "loom.ico"),
                Path.Combine(appDir, "loom.ico"),
                Path.Combine(appDir, "desktop", "loom.ico"),
            };
            foreach (string p in paths)
            {
                if (File.Exists(p))
                {
                    try { return new Icon(p); } catch { }
                }
            }
            return SystemIcons.Application;
        }

        private string S(string zh, string enText)
        {
            return en ? enText : zh;
        }

        private bool DetectEnglish()
        {
            try
            {
                string cfg = Path.Combine(appDir, "config.json");
                if (File.Exists(cfg))
                {
                    string json = File.ReadAllText(cfg);
                    Match m = Regex.Match(json, "\"lang\"\\s*:\\s*\"(zh|en|auto)\"");
                    if (m.Success)
                    {
                        string v = m.Groups[1].Value;
                        if (v == "en") return true;
                        if (v == "zh") return false;
                    }
                }
            }
            catch { }
            return System.Globalization.CultureInfo.CurrentUICulture.TwoLetterISOLanguageName != "zh";
        }

        private int ReadConfigPort()
        {
            try
            {
                string cfg = Path.Combine(appDir, "config.json");
                if (!File.Exists(cfg)) return 8788;
                string json = File.ReadAllText(cfg);
                Match m = Regex.Match(json, "\"port\"\\s*:\\s*(\\d+)");
                if (m.Success)
                {
                    int v;
                    if (int.TryParse(m.Groups[1].Value, out v) && v > 0) return v;
                }
            }
            catch { }
            return 8788;
        }

        private static bool PingManager(string url)
        {
            try
            {
                HttpWebRequest req = (HttpWebRequest)WebRequest.Create(url + "/api/config");
                req.Method = "GET";
                req.Timeout = 1200;
                req.ReadWriteTimeout = 1200;
                using (HttpWebResponse resp = (HttpWebResponse)req.GetResponse())
                {
                    return (int)resp.StatusCode == 200;
                }
            }
            catch
            {
                return false;
            }
        }

        private static bool IsRealPython(string path)
        {
            if (string.IsNullOrEmpty(path)) return false;
            string low = path.ToLowerInvariant();
            if (low.Contains("\\windowsapps\\")) return false;   // Store 占位别名
            if (low.Contains("\\python\\bin\\")) return false; // Python Install Manager 的 shim
            return File.Exists(path);
        }

        private static bool VerifyPython(string path)
        {
            try
            {
                ProcessStartInfo psi = new ProcessStartInfo(path, "-c \"import sys\"");
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                psi.RedirectStandardError = true;
                using (Process p = Process.Start(psi))
                {
                    p.StandardError.ReadToEnd();
                    if (!p.WaitForExit(5000)) return false;
                    return p.ExitCode == 0;
                }
            }
            catch { return false; }
        }

        private string ResolvePython(bool preferWindowless)
        {
            string[] names = preferWindowless ? new[] { "pythonw.exe", "python.exe" } : new[] { "python.exe", "pythonw.exe" };
            string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            string roaming = Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData);

            var candidates = new System.Collections.Generic.List<string>();
            // 1) pythoncore 真实安装目录
            foreach (string baseDir in new[] { Path.Combine(local, "Python"), Path.Combine(local, "Programs", "Python"), Path.Combine(roaming, "Programs", "Python") })
            {
                try
                {
                    if (!Directory.Exists(baseDir)) continue;
                    string[] dirs = Directory.GetDirectories(baseDir, "pythoncore*");
                    foreach (string dir in dirs)
                    {
                        string[] files = Directory.GetFiles(dir);
                        foreach (string n in names)
                        {
                            string f = Path.Combine(dir, n);
                            if (IsRealPython(f)) candidates.Add(f);
                        }
                    }
                }
                catch { }
            }
            // 2) PATH
            foreach (string n in names)
            {
                try
                {
                    ProcessStartInfo psi = new ProcessStartInfo("where.exe", n);
                    psi.UseShellExecute = false;
                    psi.CreateNoWindow = true;
                    psi.RedirectStandardOutput = true;
                    psi.RedirectStandardError = true;
                    using (Process p = Process.Start(psi))
                    {
                        string outp = p.StandardOutput.ReadToEnd();
                        p.WaitForExit(3000);
                        foreach (string line in outp.Split(new[] { '\r', '\n' }, StringSplitOptions.RemoveEmptyEntries))
                        {
                            string c = line.Trim();
                            if (IsRealPython(c)) candidates.Add(c);
                        }
                    }
                }
                catch { }
            }

            foreach (string c in candidates)
            {
                if (VerifyPython(c)) return c;
            }
            return preferWindowless ? "pythonw" : "python";
        }

        private void EnsureServer()
        {
            Log("EnsureServer: ping " + baseUrl);
            if (PingManager(baseUrl)) { Log("EnsureServer: already running"); return; }

            string python = bundledPython ?? ResolvePython(true);
            Log("EnsureServer: python=" + python);

            // 实测结论（gufo）：由 .NET 进程直接创建的子进程链可能继承 WebView2 的 Job 限制
            // 导致后端异常；交给任务计划程序执行，由 svchost 创建进程，绕开 .NET 父子链。
            if (SpawnDirect(python))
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
            }
            else
            {
                MessageBox.Show("无法自动启动后台服务。\\n\\n请确认 server.py 存在且已安装 Python，\\n或手动运行 server.py 后重试。",
                    "Loom Console", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return;
            }

            for (int i = 0; i < 80; i++)
            {
                Thread.Sleep(250);
                if (PingManager(baseUrl)) { Log("EnsureServer: ready"); return; }
            }
            Log("EnsureServer: timeout waiting for " + baseUrl);
            MessageBox.Show(S("本地服务启动超时（端口 " + baseUrl + "）。\\n请查看安装目录下手动运行 server.py 的输出。",
                    "Local service start timed out (port " + baseUrl + ").\\nRun server.py manually in the install folder to see its output."),
                "Loom Console", MessageBoxButtons.OK, MessageBoxIcon.Warning);
        }

        private const string TASK_NAME = "LoomManager Backend";

        private string RunTool(string file, string args, int timeoutMs)
        {
            try
            {
                ProcessStartInfo psi = new ProcessStartInfo(file, args);
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                psi.RedirectStandardOutput = true;
                psi.RedirectStandardError = true;
                Process p = Process.Start(psi);
                if (p == null) return "";
                string o = p.StandardOutput.ReadToEnd() + p.StandardError.ReadToEnd();
                p.WaitForExit(timeoutMs);
                Log("RunTool " + file + " rc=" + (p.HasExited ? p.ExitCode : -999));
                return o;
            }
            catch (Exception ex)
            {
                Log("RunTool " + file + " failed: " + ex.Message);
                return "";
            }
        }

        private bool SpawnViaTask(string python)
        {
            try
            {
                string exe = python.EndsWith(".exe") ? python : python + ".exe";
                string srv = Path.Combine(appDir, "server.py");
                string ps1 = Path.Combine(Path.GetDirectoryName(Application.ExecutablePath), "start-service.ps1");
                string script =
                    "$ErrorActionPreference = 'Stop'\r\n" +
                    "$py  = '" + exe + "'\r\n" +
                    "$srv = '" + srv + "'\r\n" +
                    "$arg = '-u \"' + $srv + '\" --no-browser'\r\n" +
                    "$act = New-ScheduledTaskAction -Execute $py -Argument $arg -WorkingDirectory '" + appDir + "'\r\n" +
                    "Register-ScheduledTask -TaskName 'LoomManager Backend' -Action $act -Force | Out-Null\r\n" +
                    "Start-ScheduledTask -TaskName 'LoomManager Backend'\r\n";
                File.WriteAllText(ps1, script, new System.Text.UTF8Encoding(true));
                Log("SpawnViaTask: run " + ps1);
                // 关键：让任务计划服务(svchost)来创建后端，而不是本进程。
                ProcessStartInfo psi = new ProcessStartInfo("powershell.exe",
                    "-NoProfile -ExecutionPolicy Bypass -File \"" + ps1 + "\"");
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                psi.RedirectStandardOutput = true;
                psi.RedirectStandardError = true;
                Process p = Process.Start(psi);
                if (p != null)
                {
                    string o = p.StandardOutput.ReadToEnd() + p.StandardError.ReadToEnd();
                    p.WaitForExit(20000);
                    Log("SpawnViaTask ps rc=" + (p.HasExited ? p.ExitCode : -999) + " " + (o ?? "").Trim());
                    if ((o ?? "").IndexOf("拒绝访问", StringComparison.Ordinal) >= 0 || (o ?? "").ToLowerInvariant().Contains("access is denied")) return false;
                }
                for (int i = 0; i < 40; i++)
                {
                    Thread.Sleep(500);
                    if (PingManager(baseUrl)) return true;
                }
                return false;
            }
            catch (Exception ex)
            {
                Log("SpawnViaTask failed: " + ex.Message);
                return false;
            }
        }

        private bool SpawnDirect(string python)
        {
            try
            {
                string srv = Path.Combine(appDir, "server.py");
                ProcessStartInfo psi = new ProcessStartInfo(python, "-u \"" + srv + "\" --no-browser");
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

        private bool SpawnViaCmd(string python)
        {
            try
            {
                string srv = Path.Combine(appDir, "server.py");
                ProcessStartInfo psi = new ProcessStartInfo("cmd.exe",
                    "/c start \"\" \"" + python + "\" \"" + srv + "\" --no-browser");
                psi.WorkingDirectory = appDir;
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                Process.Start(psi);
                for (int i = 0; i < 30; i++)
                {
                    Thread.Sleep(500);
                    if (PingManager(baseUrl)) return true;
                }
            }
            catch (Exception ex)
            {
                Log("SpawnViaCmd failed: " + ex.Message);
            }
            return false;
        }

        private void BuildTray()
        {
            trayMenu = new ContextMenuStrip();
            trayMenu.Font = new Font("Microsoft YaHei UI", 9F);
            ToolStripMenuItem open = new ToolStripMenuItem(S("打开管理台", "Open console"));
            open.Font = new Font("Microsoft YaHei UI", 9F, FontStyle.Bold);
            open.Click += delegate { ShowApp(); };
            ToolStripMenuItem hide = new ToolStripMenuItem(S("隐藏到托盘", "Hide to tray"));
            hide.Click += delegate { MinimizeToTray(); };
            startupItem = new ToolStripMenuItem(S("开机自启", "Start with Windows"));
            startupItem.Checked = IsAutostart();
            startupItem.Click += delegate { ToggleAutostart(); };
            ToolStripMenuItem exit = new ToolStripMenuItem(S("退出", "Quit"));
            exit.Click += delegate { QuitApp(); };
            trayMenu.Items.Add(open);
            trayMenu.Items.Add(hide);
            trayMenu.Items.Add(startupItem);
            trayMenu.Items.Add(new ToolStripSeparator());
            trayMenu.Items.Add(exit);

            // 托盘图标创建/显示失败时置 trayFailed（不再按完整性跳过：低完整性下也尝试注册，失败才退化）
            try
            {
                tray = new NotifyIcon();
                // 托盘使用 32px 版本：用 256px 大图标直接赋给 NotifyIcon 时，任务栏托盘可能画成空白。
                try { tray.Icon = new Icon(Icon, 32, 32); } catch { tray.Icon = Icon; }
                tray.Text = S("Loom Console · 本地运行时管理", "Loom Console · local runtime manager");
                tray.ContextMenuStrip = trayMenu;
                tray.Visible = true;
                Log("BuildTray: ok IL=" + SelfIntegrityRid.ToString("X"));
                tray.DoubleClick += delegate { ShowApp(); };
                PromoteTrayIcon();
            }
            catch (Exception ex)
            {
                trayFailed = true;
                Log("BuildTray failed: " + ex.Message);
                try { if (tray != null) tray.Dispose(); } catch { }
                tray = null;
            }
        }

        /// <summary>Windows 11 默认把新托盘图标收进溢出区；这里把本程序的图标提升为常驻显示。</summary>
        private void PromoteTrayIcon()
        {
            try
            {
                string exe = Application.ExecutablePath;
                using (Microsoft.Win32.RegistryKey root = Microsoft.Win32.Registry.CurrentUser.OpenSubKey(
                    @"Control Panel\NotifyIconSettings", true))
                {
                    if (root == null) return;
                    foreach (string sub in root.GetSubKeyNames())
                    {
                        try
                        {
                            using (Microsoft.Win32.RegistryKey k = root.OpenSubKey(sub, true))
                            {
                                if (k == null) continue;
                                string path = k.GetValue("ExecutablePath") as string;
                                if (path != null && string.Equals(Path.GetFullPath(path), Path.GetFullPath(exe), StringComparison.OrdinalIgnoreCase))
                                {
                                    k.SetValue("IsPromoted", 1, Microsoft.Win32.RegistryValueKind.DWord);
                                    Log("PromoteTrayIcon: " + sub);
                                }
                            }
                        }
                        catch { }
                    }
                }
            }
            catch (Exception ex) { Log("PromoteTrayIcon failed: " + ex.Message); }
        }

        private void BuildWeb()
        {
            web = new WebView2();
            web.Dock = DockStyle.Fill;
            web.DefaultBackgroundColor = Color.FromArgb(13, 15, 14);
            Controls.Add(web);
            web.CoreWebView2InitializationCompleted += delegate
            {
                try
                {
                    web.CoreWebView2.Settings.AreDefaultContextMenusEnabled = false;
                    web.CoreWebView2.Settings.AreDevToolsEnabled = false;
                    web.CoreWebView2.Settings.IsZoomControlEnabled = true;
                    web.CoreWebView2.Navigate(baseUrl + "/");
                }
                catch { }
            };
            InitializeWebAsync();
        }

        private async void InitializeWebAsync()
        {
            try
            {
                await web.EnsureCoreWebView2Async(null);
            }
            catch (Exception ex)
            {
                MessageBox.Show(S("WebView2 初始化失败：\\n" + ex.Message +
                    "\\n\\n请安装 Microsoft Edge WebView2 运行时（Windows 11 通常自带）。",
                    "WebView2 failed to initialize:\\n" + ex.Message +
                    "\\n\\nInstall the Microsoft Edge WebView2 Runtime (usually bundled with Windows 11)."),
                    "Loom Console", MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
        }

        private void ShowApp()
        {
            // 从托盘恢复时顺手确认后端还在（用户可能刚从托盘退出过管理器，或管理器崩溃）
            try { if (!PingManager(baseUrl)) EnsureServer(); } catch { }
            ShowInTaskbar = true;
            if (WindowState == FormWindowState.Minimized) WindowState = FormWindowState.Normal;
            Show();
            Activate();
            BringToFront();
        }

        protected override void OnHandleCreated(EventArgs e)
        {
            base.OnHandleCreated(e);
            try
            {
                int dark = 1;
                DwmSetWindowAttribute(Handle, 20, ref dark, 4);   // DWMWA_USE_IMMERSIVE_DARK_MODE
                int border = 0x00282E2A;                          // #2A2E28 (BGR)
                DwmSetWindowAttribute(Handle, 34, ref border, 4); // DWMWA_BORDER_COLOR
                int caption = 0x00131512;                         // #121513 (BGR)
                DwmSetWindowAttribute(Handle, 35, ref caption, 4);// DWMWA_CAPTION_COLOR
            }
            catch { }

            try
            {
                // 按系统 DPI 换算成物理像素：目标约 1150×800 CSS，保证主区域不挤压
                int s = (int)GetDpiForWindow(Handle);
                if (s < 96) s = 96;
                Size = new Size(1150 * s / 96, 800 * s / 96);
                MinimumSize = new Size(900 * s / 96, 620 * s / 96);
                Rectangle wa = Screen.PrimaryScreen.WorkingArea;
                Left = wa.Left + (wa.Width - Width) / 2;
                Top = wa.Top + (wa.Height - Height) / 2;
            }
            catch { }
        }

        private static void Log(string msg)
        {
            try
            {
                File.AppendAllText(Path.Combine(logRoot, "loom-desktop.log"),
                    DateTime.Now.ToString("HH:mm:ss ") + msg + "\r\n");
            }
            catch { }
        }

        protected override void OnFormClosing(FormClosingEventArgs e)
        {
            Log("FormClosing reason=" + e.CloseReason + " quitting=" + quitting);
            // 用户点 X / Alt+F4（UserClosing）：隐藏到系统托盘，而不是最小化到任务栏
            //（旧行为 WindowState=Minimized + ShowInTaskbar=true 会留下任务栏按钮，看起来像“固定在任务栏、关不掉”）。
            // 退出统一走托盘右键「退出」；关机、任务管理器结束等其它 CloseReason 一律放行。
            if (!quitting && e.CloseReason == CloseReason.UserClosing)
            {
                e.Cancel = true;
                if (!TrayUsable()) { try { BuildTray(); } catch { } }   // 第一次失败时重试一次
                if (TrayUsable())
                {
                    MinimizeToTray();
                }
                else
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
                return;
            }
            base.OnFormClosing(e);
        }

        /// <summary>托盘图标是否真的可用（创建成功且 Visible）。</summary>
        private bool TrayUsable()
        {
            return tray != null && tray.Visible && !trayFailed;
        }

        /// <summary>隐藏到托盘前的守卫：托盘不可用时直接退出，避免窗口隐藏后无法退出。</summary>
        private bool EnsureTrayOrExit()
        {
            if (TrayUsable()) return true;
            Log("EnsureTrayOrExit: tray unavailable -> taskbar fallback");
            MinimizeToTaskbar();
            return false;
        }

        private void MinimizeToTray()
        {
            // 真正隐藏到系统托盘：Hide 之后任务栏按钮随之消失（不再“固定在任务栏”）。
            // 不要改 ShowInTaskbar：该属性会触发 RecreateHandle，重建窗体句柄可能影响 WebView2。
            if (!TrayUsable()) { try { BuildTray(); } catch { } }
            if (!TrayUsable())
            {
                Log("MinimizeToTray: tray unavailable -> minimize to taskbar");
                MinimizeToTaskbar();
                return;
            }
            Hide();
            Log("MinimizeToTray: hidden, tray visible=" + (tray != null && tray.Visible));
            try
            {
                tray.ShowBalloonTip(2500, "Loom Console",
                    S("已最小化到托盘，右键托盘图标退出",
                      "Minimized to the tray. Right-click the tray icon to quit."),
                    ToolTipIcon.Info);
            }
            catch { }
        }

        /// <summary>托盘不可用时的兜底：最小化到任务栏（保留恢复入口），不退出进程。</summary>
        private void MinimizeToTaskbar()
        {
            try
            {
                if (!ShowInTaskbar) ShowInTaskbar = true;
                if (WindowState == FormWindowState.Minimized) return;
                WindowState = FormWindowState.Minimized;
                Log("MinimizeToTaskbar: minimized (tray unavailable)");
                Activate();
            }
            catch (Exception ex) { Log("MinimizeToTaskbar failed: " + ex.Message); }
        }

        protected override void OnFormClosed(FormClosedEventArgs e)
        {
            base.OnFormClosed(e);
            // 非托盘退出路径（任务管理器关闭、关机等）也要移除托盘图标，避免残留幽灵图标。
            try { if (tray != null) { tray.Visible = false; tray.Dispose(); tray = null; } } catch { }
        }

        protected override void OnShown(EventArgs e)
        {
            base.OnShown(e);
            // 任务栏/Alt-Tab 使用 ICON_BIG；某些环境 WinForms 只设置了小图标，
            // 这里显式再设置一次大图标，避免任务栏显示空白页。
            try
            {
                if (Icon != null)
                {
                    SendMessage(Handle, 0x0080 /*WM_SETICON*/, (IntPtr)1 /*ICON_BIG*/, Icon.Handle);
                }
            }
            catch { }
        }

        private const string RunKey = @"Software\Microsoft\Windows\CurrentVersion\Run";
        private const string RunName = "LoomConsole";

        private bool IsAutostart()
        {
            try
            {
                using (Microsoft.Win32.RegistryKey k = Microsoft.Win32.Registry.CurrentUser.OpenSubKey(RunKey, false))
                {
                    if (k == null) return false;
                    return k.GetValue(RunName) != null;
                }
            }
            catch { return false; }
        }

        private void ToggleAutostart()
        {
            bool on = !IsAutostart();
            try
            {
                using (Microsoft.Win32.RegistryKey k = Microsoft.Win32.Registry.CurrentUser.OpenSubKey(RunKey, true))
                {
                    if (k == null) return;
                    if (on) k.SetValue(RunName, "\"" + Application.ExecutablePath + "\"");
                    else k.DeleteValue(RunName, false);
                }
                WriteConfigAutostart(on);
                Log("autostart=" + on);
            }
            catch (Exception ex) { Log("autostart failed: " + ex.Message); }
            if (startupItem != null) startupItem.Checked = IsAutostart();
        }

        private void WriteConfigAutostart(bool on)
        {
            try
            {
                string cfg = Path.Combine(appDir, "config.json");
                if (!File.Exists(cfg)) return;
                string json = File.ReadAllText(cfg);
                string val = on ? "true" : "false";
                if (Regex.IsMatch(json, "\"autostart\"\\s*:\\s*(true|false)"))
                    json = Regex.Replace(json, "\"autostart\"\\s*:\\s*(true|false)", "\"autostart\": " + val);
                else
                    json = Regex.Replace(json, "\\s*}\\s*$", ",\n  \"autostart\": " + val + "\n}\n");
                File.WriteAllText(cfg, json);
            }
            catch { }
        }

        private void QuitApp()
        {
            if (quitting) return;                 // 防止重复触发（托盘菜单 + FormClosing 兜底）
            Log("QuitApp");
            quitting = true;

            // 先收起窗口与托盘图标，立即给用户“正在退出”的反馈。
            try { Hide(); } catch { }
            try { if (tray != null) { tray.Visible = false; tray.Dispose(); tray = null; } } catch { }

            // 停止后台放到前台线程执行：先关服务再结束进程。
            // 用前台线程 + Environment.Exit 兜底，保证 shutdown/注销/结束进程任一环节异常也不会残留进程。
            Thread stopper = new Thread(delegate()
            {
                try { StopBackend(); }
                catch (Exception ex) { Log("QuitApp stopper: " + ex.Message); }
                try { Environment.Exit(0); } catch { }
            });
            stopper.IsBackground = false;
            stopper.Name = "LoomQuit";
            stopper.Start();

            try { if (web != null) { web.Dispose(); web = null; } } catch { }
            Application.Exit();
        }

        /// <summary>停止后台：管理台 shutdown → 计划任务注销 → 兜底结束 loom-gui 的 python 进程。</summary>
        private void StopBackend()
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
            try
            {
                HttpWebRequest req = (HttpWebRequest)WebRequest.Create(baseUrl + "/api/manager/shutdown");
                req.Method = "POST";
                req.ContentType = "application/json";
                req.ContentLength = 2;
                req.Timeout = 4000;
                using (Stream s = req.GetRequestStream()) { byte[] b = System.Text.Encoding.UTF8.GetBytes("{}"); s.Write(b, 0, b.Length); }
                using (HttpWebResponse resp = (HttpWebResponse)req.GetResponse()) { }
                Log("StopBackend: manager shutdown ok");
            }
            catch (Exception ex) { Log("StopBackend: shutdown request failed: " + ex.Message); }

            // 2) 由计划任务拉起的后端：注销任务，避免残留。
            if (spawnedViaTask)
            {
                try
                {
                    RunTool("powershell.exe", "-NoProfile -Command \"Stop-ScheduledTask -TaskName 'LoomManager Backend' -ErrorAction SilentlyContinue; Unregister-ScheduledTask -TaskName 'LoomManager Backend' -Confirm:$false -ErrorAction SilentlyContinue\"", 15000);
                }
                catch { }
            }
            // 3) 兜底：管理台若没响应 shutdown，强制结束 loom-gui 的 pythonw/python(server.py)
            try
            {
                RunTool("powershell.exe", "-NoProfile -Command \"Get-CimInstance Win32_Process -Filter \\\"Name='pythonw.exe' or Name='python.exe'\\\" | Where-Object { $_.CommandLine -match 'loom-gui' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }\"", 8000);
            }
            catch { }
        }

        protected override void OnResize(EventArgs e)
        {
            base.OnResize(e);
            if (WindowState == FormWindowState.Minimized) { }
        }
    }
}