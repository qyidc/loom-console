param([string]$OutFile = "$env:LOCALAPPDATA\LoomConsole\logs\metrics-latest.json")
$ErrorActionPreference = "SilentlyContinue"

$memType = @"
using System;
using System.Runtime.InteropServices;
public class MemEx2 {
  [StructLayout(LayoutKind.Sequential)]
  public struct MEMORYSTATUSEX {
    public uint dwLength; public uint dwMemoryLoad;
    public ulong ullTotalPhys; public ulong ullAvailPhys;
    public ulong ullTotalPageFile; public ulong ullAvailPageFile;
    public ulong ullTotalVirtual; public ulong ullAvailVirtual;
    public ulong ullAvailExtendedVirtual;
  }
  [DllImport("kernel32.dll", SetLastError=true)]
  public static extern bool GlobalMemoryStatusEx(ref MEMORYSTATUSEX lpBuffer);
}
"@
if (-not ("MemEx2" -as [type])) { Add-Type -TypeDefinition $memType }

while ($true) {
  $now = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
  $cpu = $null
  try {
    $s = (Get-Counter '\Processor(_Total)\% Processor Time' -SampleInterval 1 -MaxSamples 1).CounterSamples[0]
    if ($s -and $s.CookedValue -ne $null) { $cpu = [math]::Round($s.CookedValue, 1) }
  } catch {}

  $ms = New-Object MemEx2+MEMORYSTATUSEX
  $ms.dwLength = [System.Runtime.InteropServices.Marshal]::SizeOf($ms)
  [void][MemEx2]::GlobalMemoryStatusEx([ref]$ms)

  $gpuUtil = $null; $ded = $null; $shared = $null
  try {
    $gc = Get-Counter '\GPU Engine(*)\Utilization Percentage', '\GPU Adapter Memory(*)\Dedicated Usage', '\GPU Adapter Memory(*)\Shared Usage' -SampleInterval 1 -MaxSamples 1
    $eng = $gc.CounterSamples | Where-Object { $_.Path -match 'engtype' }
    $util = $eng | Where-Object { $_.Path -match '3D|Compute|Render' } | Measure-Object -Property CookedValue -Maximum
    if ($util.Count -gt 0) { $gpuUtil = [math]::Round($util.Maximum, 1) }
    $dedS = $gc.CounterSamples | Where-Object { $_.Path -match 'Dedicated Usage' -and $_.Path -notmatch 'engtype' }
    if ($dedS) { $ded = [int]((($dedS | Measure-Object -Property CookedValue -Maximum).Maximum) / 1MB) }
    $shS = $gc.CounterSamples | Where-Object { $_.Path -match 'Shared Usage' -and $_.Path -notmatch 'engtype' }
    if ($shS) { $shared = [int]((($shS | Measure-Object -Property CookedValue -Maximum).Maximum) / 1MB) }
  } catch {}

  $obj = @{
    cpu            = $cpu
    mem_avail_mb   = [int]($ms.ullAvailPhys / 1MB)
    mem_total_mb   = [int]($ms.ullTotalPhys / 1MB)
    gpu_util       = $gpuUtil
    gpu_dedicated_mb = $ded
    gpu_shared_mb  = $shared
    ts             = $now
  }
  try { $json = ($obj | ConvertTo-Json -Compress); [System.IO.File]::WriteAllText($OutFile, $json, (New-Object System.Text.UTF8Encoding($false))) } catch {}
  Start-Sleep -Milliseconds 100
}
