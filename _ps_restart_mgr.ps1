$ErrorActionPreference = 'SilentlyContinue'
# 停掉旧管理器（会连带终止它拉起的下载线程），随后用 pythonw 无窗口重启
$old = Get-CimInstance Win32_Process -Filter "Name='python.exe' or Name='pythonw.exe'" |
  Where-Object { $_.CommandLine -like '*loom-gui*server.py*' }
foreach ($p in $old) { Stop-Process -Id $p.ProcessId -Force; "killed $($p.ProcessId)" }
Start-Sleep -Milliseconds 800
$pyw = 'C:\Users\sft33\AppData\Local\Python\pythoncore-3.15-64\pythonw.exe'
$wd  = 'C:\ai\loom-gui'
$log = 'C:\ai\loom-gui\logs\manager.out'
Start-Process -FilePath $pyw -ArgumentList 'server.py' -WorkingDirectory $wd -WindowStyle Hidden `
  -RedirectStandardOutput $log -RedirectStandardError 'C:\ai\loom-gui\logs\manager.err'
Start-Sleep -Seconds 2
try { $r = Invoke-RestMethod -Uri 'http://127.0.0.1:8788/api/version' -TimeoutSec 5; "manager up: $($r.data.loom.version)" } catch { "manager start failed: $_" }
