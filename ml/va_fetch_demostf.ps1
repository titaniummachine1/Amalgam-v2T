# va_fetch_demostf.ps1 - download 66 Hz SourceTV demos from demos.tf (api.demos.tf), one at a time, resumable.
# Each candidate's header is range-probed first (1200 bytes) and kept only if it records >= MinFps frames/s
# (Brygada's non-MGE servers record 22 frames/s - useless for tick-level aim analysis).
# Files are saved as dtf<id>_<name>.dem into Dest; then:  va_build_dataset.ps1 -Src <Dest> -Root <root> -MinBytesPerTick 10
#   powershell -File ml\va_fetch_demostf.ps1 -Maps mge_training_v8_beta4b,mge_chillypunch_final4_fix2 -Count 20
param(
    [string[]]$Maps = @('mge_training_v8_beta4b', 'mge_chillypunch_final4_fix2', 'mge_oihguv_sucks_b5'),
    [int]$Count = 20,
    [string]$Dest = 'C:\gitProjects\amalgam\dataset\demostf\incoming',
    [double]$MaxMB = 80,
    [int]$MinPlayers = 4,
    [int]$MinSeconds = 900,
    [double]$MinFps = 60,
    [int]$Pages = 6
)
$ErrorActionPreference = 'Continue'
New-Item -ItemType Directory -Force $Dest | Out-Null
$have = 'C:\gitProjects\amalgam\dataset\demostf\demos'
$log = 'C:\gitProjects\amalgam\dataset\logs\fetch_demostf_{0:yyyyMMdd}.log' -f (Get-Date)
function Say($m) { ('{0:HH:mm:ss} {1}' -f (Get-Date), $m) | Tee-Object -FilePath $log -Append }
$cand = @()
foreach ($map in $Maps) {
    for ($p = 1; $p -le $Pages; $p++) {
        $j = curl.exe -sS -m 60 "https://api.demos.tf/demos?map=$map&page=$p" | ConvertFrom-Json
        if (-not $j -or @($j).Count -eq 0) { break }
        $cand += @($j | Where-Object { $_.playerCount -ge $MinPlayers -and $_.duration -ge $MinSeconds -and -not $_.private_until })
    }
}
$cand = $cand | Sort-Object { $_.playerCount * $_.duration } -Descending    # most player-time first
Say ("{0} candidates on {1}" -f @($cand).Count, ($Maps -join ','))
$probe = Join-Path $Dest '_probe.hdr'
$got = 0
foreach ($x in $cand) {
    if ($got -ge $Count) { break }
    $name = 'dtf{0}_{1}' -f $x.id, $x.name
    $f = Join-Path $Dest $name
    if (Test-Path (Join-Path $have $name)) { Say "already in dataset: $name"; continue }
    curl.exe -sS -r 0-1199 -m 30 -o $probe $x.url
    $b = if (Test-Path $probe) { [IO.File]::ReadAllBytes($probe) } else { @() }
    if ($b.Length -lt 1072 -or [Text.Encoding]::ASCII.GetString($b, 0, 7) -ne 'HL2DEMO') { Say "skip $name (bad header)"; continue }
    $t = [BitConverter]::ToSingle($b, 1056); $fr = [BitConverter]::ToInt32($b, 1064)
    $fps = if ($t -gt 0) { $fr / $t } else { 0 }
    if ($fps -lt $MinFps) { Say ("skip {0} ({1:N1} frames/s)" -f $name, $fps); continue }
    $hmap = [Text.Encoding]::ASCII.GetString($b, 536, 260).Split([char]0)[0]     # header map name is authoritative
    if ($Maps -notcontains $hmap) { Say "skip $name (header map '$hmap', listing said '$($x.map)')"; continue }
    $len = [double](curl.exe -sS -m 30 -I $x.url | Select-String 'Content-Length: (\d+)' | ForEach-Object { $_.Matches[0].Groups[1].Value })
    if ($len -le 0) { Say "skip $name (no size)"; continue }
    if ($len / 1MB -gt $MaxMB) { Say ("skip {0} ({1:N1} MB > cap)" -f $name, ($len / 1MB)); continue }
    if ((Test-Path $f) -and (Get-Item $f).Length -eq [int64]$len) { Say "have $name"; $got++; continue }
    Say ("downloading {0} {1:N1} MB, {2}p, {3}s, {4:N1} fps, {5}" -f $name, ($len / 1MB), $x.playerCount, $x.duration, $fps, $x.server)
    curl.exe -L -sS -C - --retry 100 --retry-all-errors --retry-delay 3 -o $f $x.url
    $sz = if (Test-Path $f) { (Get-Item $f).Length } else { 0 }
    if ($sz -eq [int64]$len) { Say "OK $name"; $got++ } else { Say "INCOMPLETE $name ($sz of $len bytes)" }
}
Remove-Item -LiteralPath $probe -ErrorAction SilentlyContinue
Say "done: $got demos in $Dest"
