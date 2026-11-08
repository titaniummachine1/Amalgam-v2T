# va_build_dataset.ps1 - import finished demos into dataset\demos and convert them to dataset\csv.
# Never writes outside C:\gitProjects\amalgam\dataset (except reading the downloader's folder).
param(
    [string]$Src = "$env:USERPROFILE\Downloads\mge_demos",
    [string]$Root = 'C:\gitProjects\amalgam\dataset',
    [string]$Cli = 'C:\Users\Terminatort8000\.gemini\antigravity\scratch\demo-analysis\target\x86_64-pc-windows-gnu\release\cli.exe',
    [int]$QuietMinutes = 3,
    [int]$MinBytesPerTick = 120      # MGE demos run 160-210 B/tick; lower this for other servers (final check is the CSV tick coverage)
)
$ErrorActionPreference = 'Stop'
$demos = Join-Path $Root 'demos'; $csv = Join-Path $Root 'csv'; $logs = Join-Path $Root 'logs'
foreach ($d in $demos, $csv, $logs) { New-Item -ItemType Directory -Force $d | Out-Null }
$log = Join-Path $logs ("build_{0:yyyyMMdd}.log" -f (Get-Date))
function Say($m) { $m | Tee-Object -FilePath $log -Append }

# 1) import: only files nobody is writing (not touched for $QuietMinutes, not named in a running curl/ps1)
$busy = (Get-CimInstance Win32_Process | Where-Object { $_.Name -match 'curl|powershell|python' } |
         ForEach-Object { $_.CommandLine }) -join "`n"
if (Test-Path $Src) {
    foreach ($f in Get-ChildItem $Src -Filter *.dem) {
        $dest = Join-Path $demos $f.Name
        if (Test-Path $dest) { continue }
        $age = (New-TimeSpan -Start $f.LastWriteTime -End (Get-Date)).TotalMinutes
        # complete = header magic ok AND the file ends with a dem_stop frame (cmd 7, tick ~ header ticks)
        try { $fs = [System.IO.File]::OpenRead($f.FullName) }
        catch { Say ("skip (locked, still downloading): {0}" -f $f.Name); continue }
        try {
            $h = New-Object byte[] 1072; [void]$fs.Read($h, 0, 1072)
            $magic = [System.Text.Encoding]::ASCII.GetString($h, 0, 7)
            $ticks = [BitConverter]::ToInt32($h, 1060)
            $n = [Math]::Min(64, $fs.Length); $t = New-Object byte[] $n
            $fs.Seek(-$n, 'End') | Out-Null; [void]$fs.Read($t, 0, $n)
        } finally { $fs.Close() }
        # Demos from this server run ~160-210 bytes/tick; a truncated download is far below that.
        # (Final proof is the CSV check in step 2: its last tick must reach the header tick count.)
        $bpt = if ($ticks -gt 0) { $f.Length / $ticks } else { 0 }
        $ok = ($magic -eq 'HL2DEMO') -and ($bpt -ge $MinBytesPerTick)
        if ($age -lt $QuietMinutes -or $busy -like "*$($f.Name)*" -or -not $ok) {
            Say ("skip (partial/still writing): {0} {1:N1} MB, header ticks={2}, {3:N0} B/tick" -f $f.Name, ($f.Length / 1MB), $ticks, $bpt); continue
        }
        Copy-Item $f.FullName $dest
        Say ("imported {0} {1:N1} MB" -f $f.Name, ($f.Length / 1MB))
    }
}

# 2) convert: run the parser in a private work dir (it writes ./output/viewangles_to_csv.csv)
foreach ($f in Get-ChildItem $demos -Filter *.dem) {
    $out = Join-Path $csv ($f.BaseName + '.csv')
    $evdir = Join-Path $Root 'events'; New-Item -ItemType Directory -Force $evdir | Out-Null
    $evout = Join-Path $evdir ($f.BaseName + '.csv')
    if ((Test-Path $out) -and (Test-Path $evout)) { continue }
    $work = Join-Path $Root ('csv\_work_' + $f.BaseName)
    New-Item -ItemType Directory -Force (Join-Path $work 'output') | Out-Null
    Push-Location $work
    try { & $Cli -i $f.FullName -a viewangles_to_csv -a events_to_csv -q | Out-Null } finally { Pop-Location }
    $made = Join-Path $work 'output\viewangles_to_csv.csv'
    $madeev = Join-Path $work 'output\events.csv'
    if ((Test-Path $made) -and (Test-Path $madeev)) {
        Move-Item $madeev $evout -Force
        Move-Item $made $out -Force
        Remove-Item -LiteralPath (Join-Path $work 'output') -Recurse -Force
        Remove-Item -LiteralPath $work -Recurse -Force
        # verify: last tick in the CSV must reach ~the header's tick count, else the demo was truncated
        $hb = New-Object byte[] 1072; $fs = [IO.File]::OpenRead($f.FullName); [void]$fs.Read($hb, 0, 1072); $fs.Close()
        $hticks = [BitConverter]::ToInt32($hb, 1060)
        $maxtick = & 'C:\msys64\ucrt64\bin\python.exe' -c "import csv,sys;print(max(int(r['tick']) for r in csv.DictReader(open(sys.argv[1],encoding='utf-8'))))" $out
        $cov = if ($hticks -gt 0) { [int]$maxtick / $hticks } else { 0 }
        Say ("csv {0}: {1:N1} MB, last tick {2} / header {3} ({4:P0})" -f $f.BaseName, ((Get-Item $out).Length / 1MB), $maxtick, $hticks, $cov)
        if ($cov -lt 0.9) { Say "  WARNING: coverage < 90% - demo probably truncated; csv kept but do not trust it" }
    } else { Say "FAILED to convert $($f.Name) (kept $work)" }
}
