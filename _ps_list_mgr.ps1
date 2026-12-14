$ErrorActionPreference = 'SilentlyContinue'
Get-CimInstance Win32_Process -Filter "Name='python.exe' or Name='pythonw.exe'" |
  Where-Object { $_.CommandLine -like '*loom-gui*server.py*' } |
  ForEach-Object { "PID=$($_.ProcessId) :: $($_.CommandLine)" }
