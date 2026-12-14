$ErrorActionPreference = 'SilentlyContinue'
$pyw = 'C:\Users\sft33\AppData\Local\Python\pythoncore-3.15-64\pythonw.exe'
$p = Start-Process -FilePath $pyw -ArgumentList 'server.py' -WorkingDirectory 'C:\ai\loom-gui' -WindowStyle Hidden `
  -RedirectStandardOutput 'C:\ai\loom-gui\logs\manager.out' -RedirectStandardError 'C:\ai\loom-gui\logs\manager.err' -PassThru
"started pid=$($p.Id)"
Start-Sleep -Seconds 3
try { $r = Invoke-RestMethod -Uri 'http://127.0.0.1:8788/api/version' -TimeoutSec 5; "up, version=" + $r.data } catch { "not up: $_" }
exit 0
