$ErrorActionPreference = 'Stop'
$py  = 'C:\Users\sft33\AppData\Local\Python\pythoncore-3.15-64\pythonw.exe'
$srv = 'C:\ai\loom-gui\server.py'
$arg = '"' + $srv + '"'
$act = New-ScheduledTaskAction -Execute $py -Argument $arg -WorkingDirectory 'C:\ai\loom-gui'
Register-ScheduledTask -TaskName 'LoomManager Backend' -Action $act -Force | Out-Null
Start-ScheduledTask -TaskName 'LoomManager Backend'
