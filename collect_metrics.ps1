$ErrorActionPreference = 'SilentlyContinue'
$out = [ordered]@{
  cpu              = $null
  mem_avail_mb     = $null
  mem_total_mb     = $null
  gpu_util         = $null
  gpu_shared_mb    = $null
  gpu_dedicated_mb = $null
  ts               = [DateTimeOffset]::Now.ToUnixTimeMilliseconds()
}
try {
  $paths = @(
    '\Processor(_Total)\% Processor Time',
    '\Memory\Available MBytes',
    '\GPU Engine(*)\Utilization Percentage',
    '\GPU Adapter Memory(*)\shared usage',
    '\GPU Adapter Memory(*)\dedicated usage'
  )
  $cs = (Get-Counter -Counter $paths).CounterSamples
  $sharedSum = 0.0
  $dedMax = 0.0
  foreach ($s in $cs) {
    $p = $s.Path.ToLower()
    if ($p -match 'processor\(_total\)') {
      $out.cpu = [math]::Round($s.CookedValue, 1)
    }
    elseif ($p -match 'available mbytes') {
      $out.mem_avail_mb = [math]::Round($s.CookedValue, 0)
    }
    elseif ($p -match 'gpu engine') {
      if ($s.InstanceName -match 'engtype_(3d|compute)') {
        if ($null -eq $out.gpu_util -or $s.CookedValue -gt $out.gpu_util) {
          $out.gpu_util = [math]::Round($s.CookedValue, 1)
        }
      }
    }
    elseif ($p -match 'shared usage') { $sharedSum += $s.CookedValue }
    elseif ($p -match 'dedicated usage') { if ($s.CookedValue -gt $dedMax) { $dedMax = $s.CookedValue } }
  }
  $os = Get-CimInstance Win32_OperatingSystem
  if ($os) { $out.mem_total_mb = [math]::Round($os.TotalVisibleMemorySize / 1KB, 0) }
  if ($out.mem_total_mb -and (($sharedSum / 1MB) -gt ($out.mem_total_mb * 2))) {
    $out.gpu_shared_mb = $null
  } else {
    $out.gpu_shared_mb = [math]::Round($sharedSum / 1MB, 0)
  }
  # Some platforms report bogus dedicated usage (TB scale); treat > 2x physical RAM as invalid
  if ($out.mem_total_mb -and (($dedMax / 1MB) -gt ($out.mem_total_mb * 2))) {
    $out.gpu_dedicated_mb = $null
  } else {
    $out.gpu_dedicated_mb = [math]::Round($dedMax / 1MB, 0)
  }
} catch { }
$out | ConvertTo-Json -Compress
