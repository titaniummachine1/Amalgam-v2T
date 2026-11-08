# Dataset (view-angle / movement prediction)

Everything that is data lives here, never in %TEMP% or the scratchpad.
This folder is git-ignored (see `.gitignore`), only this README is tracked.

| folder  | contents |
|---------|----------|
| `demos/` | complete SourceTV `.dem` files (MGE, brygadagraczy.pl/sourcetv) |
| `csv/`   | one `<demo>.csv` per demo from demo-analysis `viewangles_to_csv`: tick,name,steam_id,origin_x,origin_y,origin_z,viewangle,pitchangle,va_delta,pa_delta |
| `logs/`  | download / conversion logs |

Rebuild after adding demos: `powershell -File ml\va_build_dataset.ps1`
(imports finished demos from `~\Downloads\mge_demos`, converts new ones to CSV).
Evaluate: `python ml\va_predict.py dataset\csv\*.csv`

Silent-aim work (pipeline, results, open items): `ml/SILENT_AIM.md`. 22 Hz demos live in `silent_eval/` only.
Rust detector outputs per demo: `verdicts/<demo>/`.

Reinstall note (2026-11-08): the earlier 152-demo corpus (2.74 GB) was lost with the
Windows reinstall. Re-pulling is slow on this link (~30 KB/s, 48 MB per demo).
