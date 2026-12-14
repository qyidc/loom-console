$end = (Get-Date).AddSeconds(30)
$hits = @()
while ((Get-Date) -lt $end) {
  Get-Process | Where-Object { $_.MainWindowHandle -ne 0 -and $_.MainWindowTitle -match 'cmd|命令提示符|PowerShell|powershell|python' } | ForEach-Object {
    $hits += ($_.Id.ToString() + ':' + $_.MainWindowTitle)
  }
  Start-Sleep -Milliseconds 400
}
if ($hits.Count -eq 0) { 'NO console/python windows visible during 30s' } else { ($hits | Select-Object -Unique) }
