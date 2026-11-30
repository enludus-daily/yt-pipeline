# Own-voice model: run the whole update after new recordings were added to Drive voice/recordings/.
#   powershell -ExecutionPolicy Bypass -File tools\voice_clone\run_voice_pipeline.ps1            # data + train + export + samples
#   ... -Stages data                     # only some stages (data, train, export, samples)
#   ... -Variant v2_A -Recs rec_v2_full  # separate dataset / model / samples\v2_A from the chosen recordings
#   ... -MaxSteps 6000 -SaveEvery 1500   # training length and checkpoint spacing
#   ... -WaitForGpuMin 240               # wait (instead of stopping) while another program uses the GPU
#   ... -Force                           # skip the GPU check (only when you are sure nothing else uses the GPU)
# Everything is written to %USERPROFILE%\voice-clone (outside the repo) and to the private Drive voice\ folder.
param(
  [string[]]$Stages = @('data', 'train', 'export', 'samples'),
  [string]$Variant = '',
  [string]$Recs = '',
  [int]$Batch = 1,   # RTX 3050 6 GB: batch 2 spills out of VRAM and is ~3x slower per clip
  [int]$MaxSteps = 8000,
  [int]$SaveEvery = 0,
  [int]$WaitForGpuMin = 0,
  [switch]$KeepVoicevoxStopped,   # do not restart VOICEVOX after training (caller restarts it at the very end)
  [switch]$Force
)
$ErrorActionPreference = 'Continue'   # python writes warnings to stderr; failures are checked via exit codes
$Root = Join-Path $env:USERPROFILE 'voice-clone'
$Py = Join-Path $Root 'Style-Bert-VITS2\venv\Scripts\python.exe'
$Script = Join-Path $PSScriptRoot 'voice_pipeline.py'
$LogDir = Join-Path $Root 'logs'
New-Item -ItemType Directory -Force $LogDir | Out-Null
$Log = Join-Path $LogDir ("pipeline_{0:yyyyMMdd_HHmmss}{1}.log" -f (Get-Date), $(if ($Variant) { "_$Variant" } else { '' }))
$env:PYTHONIOENCODING = 'utf-8'; $env:PYTHONUTF8 = '1'
$Common = @(); if ($Variant) { $Common += @('--variant', $Variant) }; if ($Recs) { $Common += @('--recs', $Recs) }
$VoicevoxExe = Join-Path $env:LOCALAPPDATA 'voicevox_engine\windows-nvidia\run.exe'

function Write-Log($m) {
  $line = "[{0:HH:mm:ss}] {1}" -f (Get-Date), $m; Write-Host $line
  try { [IO.File]::AppendAllText($Log, "$line`r`n", [Text.Encoding]::UTF8) } catch {}
}

# GPU is shared with Enludus image generation: never train at the same time.
# Compute ("C") processes other than our own TTS engines block the run.
function Test-GpuFree([int]$NeedMiB) {
  $allowed = 'voicevox_engine|AivisSpeech-Engine'
  $smi = nvidia-smi
  $compute = $smi | Select-String '^\|\s+\d+\s+\S+\s+\S+\s+(\d+)\s+C\s+' | ForEach-Object {
    $procId = [int]$_.Matches[0].Groups[1].Value
    $p = Get-Process -Id $procId -ErrorAction SilentlyContinue
    if ($p) { if ($p.Path) { $p.Path } else { $p.ProcessName } } else { "pid $procId" }
  } | Where-Object { $_ -notmatch $allowed }
  $chrome = @($smi | Select-String 'chrome\.exe')
  $util = @(); 1..5 | ForEach-Object { $util += [int](nvidia-smi --query-gpu=utilization.gpu --format=csv,noheader,nounits); Start-Sleep 1 }
  $mem = (nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader,nounits) -split ',' | ForEach-Object { [int]$_.Trim() }
  $free = $mem[1] - $mem[0]
  $avg = ($util | Measure-Object -Average).Average
  Write-Log ("GPU: util avg {0:N0}%, VRAM free {1} MiB / {2} MiB, other compute processes: {3}, chrome on GPU: {4}" -f $avg, $free, $mem[1], ($(if ($compute) { $compute -join ', ' } else { 'none' })), $chrome.Count)
  if ($chrome.Count -gt 0) { Write-Log "CHROME_GPU: Chrome is using the GPU ($($chrome.Count) processes)" }
  if ($compute) { return "BUSY: another program is computing on the GPU ($($compute -join ', ')) - maybe Enludus image generation" }
  if ($avg -gt 30) { return "BUSY: GPU utilization $([int]$avg)%" }
  if ($free -lt $NeedMiB) { return "VRAM: not enough free VRAM ($free MiB, need $NeedMiB MiB) - close games / image tools and retry" }
  return $null
}

# returns $null when the GPU can be used; waits up to -WaitForGpuMin while another program is busy on it
function Wait-GpuFree([int]$NeedMiB) {
  $deadline = (Get-Date).AddMinutes($WaitForGpuMin)
  while ($true) {
    $why = Test-GpuFree $NeedMiB
    if (-not $why -or $Force) { return $null }
    if ((Get-Date) -ge $deadline) { return $why }
    Write-Log "waiting for the GPU: $why"
    Start-Sleep 60
  }
}

function Invoke-Stage($name, [string[]]$extra) {
  $t = Get-Date
  Write-Log "== $name $($Common -join ' ')"
  & $Py -I -X utf8 $Script @Common $name @extra 2>&1 | ForEach-Object {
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
  try { Start-ScheduledTask -TaskName 'AivisSpeech Engine' -ErrorAction Stop }
  catch { Start-Process -FilePath $aivis -ArgumentList '--host', '127.0.0.1', '--port', '10101' -WorkingDirectory (Split-Path $aivis) -WindowStyle Hidden }
  for ($i = 0; $i -lt 60; $i++) { Start-Sleep 5; try { Invoke-WebRequest http://127.0.0.1:10101/version -UseBasicParsing -TimeoutSec 3 | Out-Null; return } catch {} }
  throw 'AivisSpeech Engine did not start'
}

function Stop-Voicevox {
  $vv = Get-Process run -ErrorAction SilentlyContinue | Where-Object Path -like '*voicevox_engine*'
  if ($vv) { Write-Log 'stopping VOICEVOX engine to free VRAM'; $vv | Stop-Process -Force; Start-Sleep 3; return $true }
  return $false
}

function Start-Voicevox {
  # its logon task may be disabled on purpose, so start the engine directly (same arguments as the task)
  if (Get-Process run -ErrorAction SilentlyContinue | Where-Object Path -like '*voicevox_engine*') { return }
  Write-Log 'starting VOICEVOX engine (port 50021)'
  Start-Process -FilePath $VoicevoxExe -ArgumentList '--use_gpu', '--host', '127.0.0.1' -WorkingDirectory (Split-Path $VoicevoxExe) -WindowStyle Hidden
}

$Stages = @($Stages | ForEach-Object { $_ -split ',' } | Where-Object { $_ })   # -File passes "a,b" as one string
Write-Log "stages: $($Stages -join ', ')   variant: '$Variant' recs: '$Recs'   log: $Log"
foreach ($s in $Stages) {
  switch ($s) {
    'data' {
      $why = Wait-GpuFree 2500; if ($why) { Write-Log "STOP: $why"; exit 2 }
      Invoke-Stage 'data' @()
    }
    'train' {
      $stoppedVv = Stop-Voicevox
      $why = Wait-GpuFree 3000
      if ($why) { Write-Log "STOP: $why"; if ($stoppedVv -and -not $KeepVoicevoxStopped) { Start-Voicevox }; exit 2 }
      $t = Get-Date
      $extra = @('--batch', "$Batch", '--max-steps', "$MaxSteps"); if ($SaveEvery -gt 0) { $extra += @('--save-every', "$SaveEvery") }
      try { Invoke-Stage 'train' $extra }
      finally { if ($stoppedVv -and -not $KeepVoicevoxStopped) { Start-Voicevox } }
      Write-Log ("training total {0:N1} min" -f ((Get-Date) - $t).TotalMinutes)
    }
    'export' { Start-Aivis; Invoke-Stage 'export' @() }
    'samples' { Start-Aivis; Invoke-Stage 'samples' @() }
    default { throw "unknown stage $s" }
  }
}
Invoke-Stage 'status' @()
Write-Log 'all done'
