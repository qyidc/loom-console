$root = 'C:\Users\sft33\AppData\Local\LoomConsole'
Get-CimInstance Win32_Process |
  Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($root, 'OrdinalIgnoreCase') } |
  ForEach-Object { Write-Output ("kill {0} {1}" -f $_.ProcessId, $_.Name); Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Get-Process 'Loom Console' -ErrorAction SilentlyContinue | ForEach-Object { Write-Output ("kill {0} Loom Console" -f $_.Id); Stop-Process -Id $_.Id -Force -ErrorAction SilentlyContinue }
