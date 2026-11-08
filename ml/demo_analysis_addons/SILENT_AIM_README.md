# silent_aim algorithm (local addition)

* Code: `src/algorithms/silent_aim_llr.rs`, registered in `src/lib.rs` and `src/lib/algorithm.rs`. GUI code unchanged.
* Model: `models/silent_aim_model.json` (compiled in via `include_str!`). Regenerate with
  `python C:\gitProjects\amalgam\ml\va_export.py ...` and copy it here, then rebuild.
* Also added: `src/algorithms/events_to_csv.rs` (hurt/fire/spawn/teleport events to `output/events.csv`).
* Full documentation, results and open items: `C:\gitProjects\amalgam\ml\SILENT_AIM.md`.

Build (Windows, GNU target):

    cargo build --release --bin cli --target x86_64-pc-windows-gnu --offline
    cargo build --release --bin gui --features gui --target x86_64-pc-windows-gnu --offline
