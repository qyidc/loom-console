$seen = @{}
$hits = @()
for ($i = 0; $i -lt 25; $i++) {
  Get-Process | Where-Object { $_.MainWindowHandle -ne 0 -and $_.MainWindowTitle } | ForEach-Object {
    $k = $_.Id.ToString() + ':' + $_.MainWindowTitle
    if (-not $seen.ContainsKey($k)) {
      $seen[$k] = 1
      if ($_.MainWindowTitle -match 'cmd|命令提示符|PowerShell|powershell') { $hits += $k }
    }
  }
  Start-Sleep -Milliseconds 700
}
if ($hits.Count -eq 0) { 'NO console windows appeared in 25s' } else { 'FOUND:'; $hits }
