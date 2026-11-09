# va_run_verdicts.ps1 - run the Rust silent_aim algorithm (model compiled into cli.exe) on every demo in <Root>\demos
# that has no verdict yet. Writes <Root>\verdicts\<demo>\detections.json and output\silent_aim_shots.csv (per-shot dump
# for va_season_merge.py). Demos with an empty CSV (empty server) are skipped.
param(
    [string]$Root = 'C:\gitProjects\amalgam\dataset',
    [string]$Cli = 'C:\Users\Terminatort8000\.gemini\antigravity\scratch\demo-analysis\target\x86_64-pc-windows-gnu\release\cli.exe',
    [switch]$Force
)
$env:SILENT_AIM_DUMP = '1'
foreach ($f in Get-ChildItem (Join-Path $Root 'demos') -Filter *.dem) {
    $csv = Join-Path $Root ('csv\' + $f.BaseName + '.csv')
    if ((Test-Path $csv) -and (Get-Item $csv).Length -lt 10000) { "skip (empty server) $($f.BaseName)"; continue }
    $dir = Join-Path $Root ('verdicts\' + $f.BaseName)
    if ((Test-Path (Join-Path $dir 'detections.json')) -and -not $Force) { continue }
    New-Item -ItemType Directory -Force (Join-Path $dir 'output') | Out-Null
    $sw = [Diagnostics.Stopwatch]::StartNew()
    Push-Location $dir
    try { & $Cli -i $f.FullName -a silent_aim -q | Out-File -Encoding utf8 detections.json } finally { Pop-Location }
    "{0,-60} {1,5:N1}s" -f $f.BaseName, $sw.Elapsed.TotalSeconds
}
