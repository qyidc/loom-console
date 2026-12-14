$ErrorActionPreference = 'SilentlyContinue'
$p = Get-Process -Id 32560 -ErrorAction SilentlyContinue
if ($p) { Stop-Process -Id 32560 -Force; "stopped 32560" } else { "already gone" }
Start-Sleep -Milliseconds 1000
$still = Get-NetTCPConnection -LocalPort 8788 -State Listen -ErrorAction SilentlyContinue
"port8788 listen: " + ($(if ($still) { "yes" } else { "no" }))
$pyw = 'C:\Users\sft33\AppData\Local\Python\pythoncore-3.15-64\pythonw.exe'
Start-Process -FilePath $pyw -ArgumentList 'server.py' -WorkingDirectory 'C:\ai\loom-gui' -WindowStyle Hidden `
  -RedirectStandardOutput 'C:\ai\loom-gui\logs\manager.out' -RedirectStandardError 'C:\ai\loom-gui\logs\manager.err'
Start-Sleep -Seconds 2
$r = Invoke-RestMethod -Uri 'http://127.0.0.1:8788/api/models/download/progress' -TimeoutSec 5
"progress keys: " + (($r.data | Get-Member -MemberType NoteProperty).Name -join ',')
