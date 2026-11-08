# Silent-aim detection from SourceTV demos

Status 2026-11-08. Classical statistics only (no neural network). Hitscan weapons only. Data: Brygada Graczy MGE
SourceTV demos (`mge_training_v8_beta4b`), recorded at 66 snapshots/s.

## Idea in one paragraph

For every shot we ask: where would the view angle have been if nothing had overridden it? The answer is a
2nd-order polynomial through the 3 ticks before and the 3 ticks after the shot (the shot tick itself is never
used). The gap between that counterfactual and the recorded angle is scored as a likelihood ratio between "legit
aim noise for this mouse speed" and "angle overridden onto a hit point (head / chest / feet) or by a generic
override". All anomalies of one shot multiply together: size relative to speed, direction relative to the motion,
how exactly it lands on the hitbox, and whether the past and future trajectories agree. Then the PLAYER is
judged, not the shot: innocent by default, convicted only when all his shots together prove an aimbot share > 0
beyond what clean play produces (court model), and only then are his individual shots marked.

## Data layout (`C:\gitProjects\amalgam\dataset`, git-ignored)

| path | content |
|---|---|
| `demos/` | complete 66 Hz MGE demos (11 usable, ~9 h; `12-56` is truncated) |
| `csv/`, `events/` | per-tick view angles + positions, and hurt/fire/spawn/teleport events per demo |
| `silent_eval/2fort`, `silent_eval/orange` | 22 Hz demos (every 3rd tick recorded). NOT used: a one-tick snap is invisible 2/3 of the time. Kept apart from the movement-simulation training data. |
| `verdicts/<demo>/` | Rust detector output per demo (`detections.json`, `output/silent_aim_shots.csv`) |
| `logs/` | every run's console output |

Build/refresh: `powershell -File ml\va_fetch.ps1 -Server tfmge -Count N -Dest dataset\incoming_mge` then
`powershell -File ml\va_build_dataset.ps1 -Src dataset\incoming_mge`.
Tick rate check: demo header `frames/s` must be ~66.7 (see `dataset/silent_eval/README.md`).

## Scripts (`ml/`)

| script | what it does |
|---|---|
| `va_predict.py`, `va_ar.py` | view-angle extrapolation baselines (damped velocity best at 4-10 ticks; linear AR no better) |
| `va_traj.py` | gap-interpolation models; poly2 +-3 ticks beats damped (p95 1.33 vs 1.93 deg at medium speed) |
| `va_silent.py`, `va_silent2.py` | first spike detectors (two-sided residual, head gate) - superseded |
| `va_llr.py` | stacked per-shot log-likelihood ratio (reference implementation) |
| `va_tune.py`, `va_tune2.py` | SPSA tuning; `va_tune2` = paired 60% fake mix, shuffled 70/30 split + holdout demo |
| `va_stress.py`, `va_testmix.py`, `va_overshoot.py` | stress scenarios, paired fake-vs-real tests, overshoot snap-back test |
| `va_compare.py` | port of the repo rule `teltta/angle_history` for side-by-side scoring |
| `va_audit.py` | audit of the top-scoring real shots + per-player excess |
| `va_risk.py` | CUSUM-style accumulator with decay (modelled on titaniummachine1/Cheater_Detection Evidence_system) |
| `va_player.py`, `va_season.py` | player-level "court" verdict (mixture GLR) and whole-season view |
| `va_export.py` | freezes the model into `silent_aim_model.json` for Rust |
| `va_season_merge.py` | joins Rust per-shot dumps from several demos into season verdicts |
| `va_anchor.py` | shot-to-damage lag per weapon (projectiles land ~14 ticks after the shot) |

Parameters: `va_params_hitscan_v3.json` (current), v2/v1 kept. Frozen model: `silent_aim_model.json`.

## Model

* Trajectory: poly order 2, ticks c-3..c-1, c+1..c+3 (weights in the model JSON).
* Legit noise H0: Student-t (nu ~4.6) on the along-motion and across-motion residual, scale per speed regime
  (still < 0.5, medium < 2, fast < 6, flick >= 6 deg/tick), widened by the disagreement of past-only and
  future-only extrapolation (a real U-turn is ambiguous, a snap-back is not).
* Silent aim H1: override onto head (sigma 0.43 deg), chest (2.7), feet (1.6), or a generic override within 30 deg.
* Shot score = best of ticks shot-2..shot+2, calibrated to a likelihood ratio from clean shots vs paired fakes.
* Player: G = max_pi sum log(1 - pi + pi * LR). Thresholds from bootstrapped clean play: suspicious G >= 2.35,
  cheater G >= 6.41 (worst clean value seen + 2.0 margin, flattened over shot counts for padding).

## Results (simulated aimbot injected into real play; real players assumed clean)

| test | result |
|---|---|
| vs repo rule `teltta/angle_history`, holdout demo, ~0 false alarms | head snaps caught 96% vs 3.4%; all fakes 21% vs 6% |
| same, our 0.1% setting (realised 0.02-0.09%) | all fakes 69% vs 6% |
| repo rule on 2.9 h clean MGE | 1 detection, a false positive (2-tick wiggle at no one, no damage) |
| overshoot snap-back, 5/10/20 deg past the head | 96 / 99 / 99% at 0.3% (repo rule 0 / 14 / 14%) |
| overshoot snap-back 1 deg | 25% at 0.3%, 70% at 1% (inside normal jitter) |
| player verdict, cheater using silent aim on 1% of shots | convicted 94% within 15 min, 100% within 30 min |
| marking shots of a convicted player | precision 98-99%, recall 60-72% |

## Using it in the GUI / CLI (demo-analysis)

Algorithm `silent_aim` (`src/algorithms/silent_aim_llr.rs`, model `models/silent_aim_model.json`, compiled in).
GUI: Cheat analyser tab -> tick `silent_aim` -> Open .dem -> Analyse. Every player gets one `silent_aim/verdict`
(verdict, risk % of conviction, G, estimated aimbot share, evidence for / against, top 5 moments with the yaw/pitch
deltas t-3..t+3). Suspicious or convicted players also get their flagged shots as `silent_aim/moment`, so they sort
to the top of the player list. CLI: `cli.exe -i demo.dem -a silent_aim -q`.
Set `SILENT_AIM_DUMP=1` to write `output/silent_aim_shots.csv` (input for `va_season_merge.py`).
`SILENT_AIM_SELFTEST=<steamid64>:<share>` injects perfect head snaps for a demo - testing only, never for cases.
Rust matches Python to 1.6e-4 on all 4157 shots of demo 15-02; a 1-hour demo takes ~1 s.
Build: `cargo build --release --bin cli --target x86_64-pc-windows-gnu --offline` and
`cargo build --release --bin gui --features gui --target x86_64-pc-windows-gnu --offline`
(PATH needs `%USERPROFILE%\.cargo\bin` and `C:\msys64\ucrt64\bin`).

## Real-world check (demo 17-42, never used in tuning)

* "PowerPoint" (76561198615171803): convicted, G = 45.5 on 400 hitscan shots (minigun + weapon 43). Repeated
  still mouse -> one-tick excursion toward the target -> exact return to the previous angle (ticks 134468,
  144871-145568). The user confirms this is a known cheater. Public check 2026-11-08: no VAC/game ban shown,
  level-2 profile with 17.5 h of TF2 (fresh account); no searchable Brygada ban list exists.
* "wheatley" (76561199203254133): was G = 8.7 before the weapon filter - almost all of it from demoman sticky /
  grenade fire (weapons 24, 23) scored as "misses". With hitscan-only shots (184): innocent, G = 0.
* Season over 11 MGE demos (~9 h, 26 players with >= 30 hitscan shots): 25 innocent, 1 convicted (PowerPoint).

## Rust-only rules (not in the Python research scripts)

* Only shots fired with a hitscan weapon are scored (weapon held on the shot tick, from the entity's server class:
  scatterguns, pistols, shotguns, minigun, sniper rifles, SMG, revolver; not rockets, pipes, stickies, syringes,
  flamethrower, crossbow, Rescue Ranger). `SILENT_AIM_ALL_WEAPONS=1` turns this off. The Python tuning/thresholds
  included projectile misses in the clean null, so the Rust thresholds are, if anything, conservative.
* GUI parameter `min_cheater_G` (default 10.0, user choice for safety with pro players): conviction needs
  G >= max(model threshold 6.41, min_cheater_G); between 2.35 and that it is "suspicious (needs manual review)".
  A cheater snapping on 5% of hits in a 17-min demo scored G = 7.2: suspicious at the default floor, convicted at 6.41.

## Open items

1. The real offset between the fire event and the recorded override is not measured (window +-2 ticks covers it;
   PowerPoint's excursions sit at shot+1 - worth anchoring at shot+1 once more cheater examples exist).
2. Python research scripts do not have the hitscan-weapon filter yet (they need the weapon per tick in the CSV).
3. Projectiles (anchor at the fire tick, target = victim at impact), multi-tick lingers, continuous aimbot
   (minigun/SMG), smooth/assist aimbot and triggerbot are not covered yet.
4. Explicit defence evidence (headshot/crit flag of the hurt event) is not logged yet.
5. One real cheater (PowerPoint) so far; all detection rates in the tables are against simulated silent aim.
