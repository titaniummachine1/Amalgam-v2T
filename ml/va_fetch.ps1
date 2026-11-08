# va_fetch.ps1 - download Brygada Graczy SourceTV demos one at a time (resumable, slow-link friendly)
# into C:\gitProjects\amalgam\dataset\incoming, then run va_build_dataset.ps1 -Src <that folder>.
#   powershell -File ml\va_fetch.ps1 -Server tf2fort -Count 8
param(
    [string]$Server = 'tf2fort',
    [int]$Count = 8,
    [string]$Dest = 'C:\gitProjects\amalgam\dataset\incoming',
    [double]$MaxMB = 80
)
$ErrorActionPreference = 'Continue'
New-Item -ItemType Directory -Force $Dest | Out-Null
$log = 'C:\gitProjects\amalgam\dataset\logs\fetch_{0}_{1:yyyyMMdd}.log' -f $Server, (Get-Date)
function Say($m) { ('{0:HH:mm:ss} {1}' -f (Get-Date), $m) | Tee-Object -FilePath $log -Append }
$ua = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'
$h = (curl.exe -sS -L -m 60 -A $ua "https://brygadagraczy.pl/sourcetv/sv.php?id=$Server") -join "`n"
$m = [regex]::Matches($h, "DownloadDemo\(\s*['""]([0-9A-Za-z_-]+)['""]\s*\)[^>]*>(?:<[^>]+>)*([^<]+\.dem)")
Say "listing $Server -> $($m.Count) demos"
$got = 0
foreach ($x in $m) {
    if ($got -ge $Count) { break }
    $id = $x.Groups[1].Value; $name = $x.Groups[2].Value.Trim()
    $f = Join-Path $Dest $name
    if (Test-Path (Join-Path 'C:\gitProjects\amalgam\dataset\demos' $name)) { Say "already in dataset: $name"; continue }
    $url = "https://drive.usercontent.google.com/download?id=$id&export=download&confirm=t"
    $len = [double](curl.exe -sS -m 30 -I $url | Select-String 'Content-Length: (\d+)' | ForEach-Object { $_.Matches[0].Groups[1].Value })
    if ($len -le 0) { Say "skip $name (no size)"; continue }
    if ($len / 1MB -gt $MaxMB) { Say ("skip {0} ({1:N1} MB > cap)" -f $name, ($len / 1MB)); continue }
    if ((Test-Path $f) -and (Get-Item $f).Length -eq [int64]$len) { Say "have $name"; $got++; continue }
    Say ("downloading {0} {1:N1} MB" -f $name, ($len / 1MB))
    curl.exe -L -sS -C - --retry 100 --retry-all-errors --retry-delay 3 -o $f $url
    $sz = if (Test-Path $f) { (Get-Item $f).Length } else { 0 }
    $magic = if ($sz -ge 8) { [Text.Encoding]::ASCII.GetString([IO.File]::ReadAllBytes($f)[0..6]) } else { '' }
    if ($sz -eq [int64]$len -and $magic -eq 'HL2DEMO') { Say "OK $name"; $got++ } else { Say "INCOMPLETE $name ($sz of $len bytes, magic '$magic')" }
}
Say "done: $got demos in $Dest"
