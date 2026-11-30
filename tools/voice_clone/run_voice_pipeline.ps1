# Own-voice model: run the whole update after new recordings were added to Drive voice/recordings/.
#   powershell -ExecutionPolicy Bypass -File tools\voice_clone\run_voice_pipeline.ps1            # data + train + export + samples
#   ... -Stages data                     # only some stages (data, train, export, samples)
#   ... -Force                           # skip the GPU check (only when you are sure nothing else uses the GPU)
# Everything is written to %USERPROFILE%\voice-clone (outside the repo) and to the private Drive voice\ folder.
param(
  [string[]]$Stages = @('data', 'train', 'export', 'samples'),
  [int]$Batch = 1,   # RTX 3050 6 GB: batch 2 spills out of VRAM and is ~3x slower per clip
  [switch]$Force
)
$ErrorActionPreference = 'Continue'   # python writes warnings to stderr; failures are checked via exit codes
$Root = Join-Path $env:USERPROFILE 'voice-clone'
$Py = Join-Path $Root 'Style-Bert-VITS2\venv\Scripts\python.exe'
$Script = Join-Path $PSScriptRoot 'voice_pipeline.py'
$LogDir = Join-Path $Root 'logs'
New-Item -ItemType Directory -Force $LogDir | Out-Null
$Log = Join-Path $LogDir ("pipeline_{0:yyyyMMdd_HHmmss}.log" -f (Get-Date))
$env:PYTHONIOENCODING = 'utf-8'; $env:PYTHONUTF8 = '1'

function Write-Log($m) {
  $line = "[{0:HH:mm:ss}] {1}" -f (Get-Date), $m; Write-Host $line
  try { [IO.File]::AppendAllText($Log, "$line`r`n", [Text.Encoding]::UTF8) } catch {}
}

# GPU is shared with Enludus image generation: never train at the same time.
# Compute ("C") processes other than our own TTS engines block the run.
function Test-GpuFree([int]$NeedMiB) {
  $allowed = 'voicevox_engine|AivisSpeech-Engine'
  $compute = nvidia-smi | Select-String '^\|\s+\d+\s+\S+\s+\S+\s+(\d+)\s+C\s+' | ForEach-Object {
    $procId = [int]$_.Matches[0].Groups[1].Value
    $p = Get-Process -Id $procId -ErrorAction SilentlyContinue
    if ($p) { if ($p.Path) { $p.Path } else { $p.ProcessName } } else { "pid $procId" }
  } | Where-Object { $_ -notmatch $allowed }
  $util = @(); 1..5 | ForEach-Object { $util += [int](nvidia-smi --query-gpu=utilization.gpu --format=csv,noheader,nounits); Start-Sleep 1 }
  $mem = (nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader,nounits) -split ',' | ForEach-Object { [int]$_.Trim() }
  $free = $mem[1] - $mem[0]
  $avg = ($util | Measure-Object -Average).Average
  Write-Log ("GPU: util avg {0:N0}%, VRAM free {1} MiB / {2} MiB, other compute processes: {3}" -f $avg, $free, $mem[1], ($(if ($compute) { $compute -join ', ' } else { 'none' })))
  if ($compute) { return "another program is computing on the GPU ($($compute -join ', ')) - maybe Enludus image generation" }
  if ($avg -gt 30) { return "GPU is busy (utilization $([int]$avg)%)" }
  if ($free -lt $NeedMiB) { return "not enough free VRAM ($free MiB, need $NeedMiB MiB) - close games / image tools and retry" }
  return $null
}

function Invoke-Stage($name, [string[]]$extra) {
  $t = Get-Date
  Write-Log "== $name"
  & $Py -I -X utf8 $Script $name @extra 2>&1 | ForEach-Object {
    $l = "$_"; Write-Host $l
    try { [IO.File]::AppendAllText($Log, "$l`r`n", [Text.Encoding]::UTF8) } catch {}
  }
  if ($LASTEXITCODE -ne 0) { Write-Log "stage $name FAILED (exit $LASTEXITCODE). log: $Log"; exit 1 }
  Write-Log ("== $name done in {0:N1} min" -f ((Get-Date) - $t).TotalMinutes)
}

$aivis = Join-Path $Root 'AivisSpeech-Engine\Windows-x64\run.exe'
function Start-Aivis {
  try { Invoke-WebRequest http://127.0.0.1:10101/version -UseBasicParsing -TimeoutSec 3 | Out-Null; return } catch {}
  Write-Log 'starting AivisSpeech Engine (port 10101)'
  Start-Process -FilePath $aivis -ArgumentList '--host', '127.0.0.1', '--port', '10101' -WorkingDirectory (Split-Path $aivis) -WindowStyle Hidden
  for ($i = 0; $i -lt 60; $i++) { Start-Sleep 5; try { Invoke-WebRequest http://127.0.0.1:10101/version -UseBasicParsing -TimeoutSec 3 | Out-Null; return } catch {} }
  throw 'AivisSpeech Engine did not start'
}

$Stages = @($Stages | ForEach-Object { $_ -split ',' } | Where-Object { $_ })   # -File passes "a,b" as one string
Write-Log "stages: $($Stages -join ', ')   log: $Log"
foreach ($s in $Stages) {
  switch ($s) {
    'data' {
      if (-not $Force) { $why = Test-GpuFree 2500; if ($why) { Write-Log "STOP: $why"; exit 2 } }
      Invoke-Stage 'data' @()
    }
    'train' {
      $stoppedVv = $false
      if (-not $Force) {
        $why = Test-GpuFree 3000
        if (-not $why -or $why -like 'not enough free VRAM*') {
          # our own VOICEVOX engine (GPU mode) holds VRAM: pause it during training, restart afterwards
          $vv = Get-Process run -ErrorAction SilentlyContinue | Where-Object Path -like '*voicevox_engine*'
          if ($vv) { Write-Log 'pausing VOICEVOX engine during training to free VRAM'; $vv | Stop-Process -Force; $stoppedVv = $true; Start-Sleep 3; $why = Test-GpuFree 3000 }
        }
        if ($why) { Write-Log "STOP: $why"; if ($stoppedVv) { Start-ScheduledTask -TaskName 'VOICEVOX Engine' }; exit 2 }
      }
      $t = Get-Date
      try { Invoke-Stage 'train' @('--batch', "$Batch") }
      finally { if ($stoppedVv) { Write-Log 'restarting VOICEVOX engine'; Start-ScheduledTask -TaskName 'VOICEVOX Engine' } }
      Write-Log ("training total {0:N1} min" -f ((Get-Date) - $t).TotalMinutes)
    }
    'export' { Start-Aivis; Invoke-Stage 'export' @() }
    'samples' { Start-Aivis; Invoke-Stage 'samples' @() }
    default { throw "unknown stage $s" }
  }
}
Invoke-Stage 'status' @()
Write-Log 'all done'
