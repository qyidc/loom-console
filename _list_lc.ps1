param([string]$Root = 'C:\Users\sft33\AppData\Local\LoomConsole', [string]$Out = 'C:\ai\_lc_procs.txt')
$p = Get-CimInstance Win32_Process |
  Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($Root, 'OrdinalIgnoreCase') } |
  Select-Object ProcessId, Name, ExecutablePath
$lines = @()
if ($p) { foreach ($x in $p) { $lines += ("{0}`t{1}`t{2}" -f $x.ProcessId, $x.Name, $x.ExecutablePath) } } else { $lines += 'NONE' }
$lines | Set-Content -Path $Out -Encoding UTF8
Get-Content $Out
