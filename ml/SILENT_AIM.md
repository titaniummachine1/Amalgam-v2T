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
| `demos/` | Brygada Graczy 66 Hz MGE demos: 30 files, 25 usable (~14.7 h; `12-56` truncated, 4 empty-server files skipped). Brygada's listing is exhausted as of 2026-11-09 (it keeps ~2 days). |
| `demostf/` | 66 Hz MGE demos from demos.tf (serveme, QuickServer, other servers; other players): an independent test set, same layout (`demos/ csv/ events/ verdicts/`). Never used for tuning. 40 demos, 30.2 h (2020-2026), v4 verdicts 2026-11-09: 168 player-demos innocent; season merge 154 players, 0 suspicious, 0 convicted. |
| `csv/`, `events/` | per-tick view angles + positions, and hurt/fire/spawn/teleport events per demo |
| `silent_eval/2fort`, `silent_eval/orange` | 22 Hz demos (every 3rd tick recorded). NOT used: a one-tick snap is invisible 2/3 of the time. Kept apart from the movement-simulation training data. |
| `verdicts/<demo>/` | Rust detector output per demo (`detections.json`, `output/silent_aim_shots.csv`) |
| `logs/` | every run's console output |

Build/refresh: `powershell -File ml\va_fetch.ps1 -Server tfmge -Count N -Dest dataset\incoming_mge` then
`powershell -File ml\va_build_dataset.ps1 -Src dataset\incoming_mge`.
Tick rate check: demo header `frames/s` must be ~66.7 (see `dataset/silent_eval/README.md`).

Sources at 66 frames/s (header probe = 1,200-byte range request, `frames / playback_time`, checked 2026-11-09):
- Brygada `tfmge` only. All other Brygada servers (`tf2fort`, `tforange`, `tfcrits`) record 22.2 frames/s; `tfboss`,
  `tfcasual`, `tfcrazy`, `tfjb` and `tftrade` list nothing.
- demos.tf: serveme.tf, UGC and league uploads are 66.7 frames/s; TF2-QuickServer uploads are 25-33 frames/s. The API
  `map=` filter works but filenames lie (an "auto-...-pl_upward" file can be an MGE map), so
  `ml\va_fetch_demostf.ps1` checks the header frame rate AND the header map name before downloading.
  `powershell -File ml\va_fetch_demostf.ps1 -Count 40 -MaxMB 120` then
  `powershell -File ml\va_build_dataset.ps1 -Src dataset\demostf\incoming -Root dataset\demostf -MinBytesPerTick 10`
  and `powershell -File ml\va_run_verdicts.ps1 -Root dataset\demostf`; table: `python ml\va_verdict_table.py dataset\demostf\verdicts`.
- Some players' angles change only every 2nd tick (client fps / cmdrate) even in 66 Hz demos. That is a property of
  the player, not of the recording.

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

## Refinement 2026-11-09: spline path, closest point, personal inertia (Python, not yet in Rust)

* Counterfactual = smoothing spline (min-acceleration energy, +-3 ticks, lambda 0.3, 4 samples per tick)
  instead of the 2nd-order polynomial. Interpolating (exact) splines were WORSE (they chase quantisation noise);
  the smoothing spline beats the polynomial in the tails (still p99 0.80 -> 0.58 deg, medium 2.15 -> 1.98).
* Closest point: the residual is measured to the nearest point of the spline path within +-0.5 tick of the shot,
  so legit sub-tick command timing stops counting as deviation (`--traj=acc_3_0.3 --twarp=0.5`).
* Personal inertia (`va_inertia.py`): each player's own median angular acceleration per speed regime relative to the
  population (p10 0.70, p50 0.90, p90 3.0 over 35 player-demos); legit-noise scale x ratio^0.5.
* Paired 60% fake test, thresholds from train shots, 3 HOLDOUT demos (19,589 shots), v3 parameters (not retuned):

| setting 0.1% / 0.3% | caught | false alarms | 1 deg snap | 5 deg snap |
|---|---|---|---|---|
| poly2 (shipped in Rust) | 70.0 / 74.6% | 0.05 / 0.20% | 12.3% | 76.4% |
| spline | 71.4 / 75.3% | 0.06 / 0.25% | 12.8% | 78.3% |
| spline + closest point 0.5 + inertia 0.5 | **74.3 / 77.3%** | 0.07 / **0.17%** | **16.7%** | **82.0%** |

  Next: retune with SPSA for the new model, port to Rust (`silent_aim_llr.rs`), re-export the model.

* Combat reference (user, 2026-11-09): legit-noise scales and inertia measured on ticks within +-11 of HITSCAN
  damage the player dealt (damage tick +-2 excluded) instead of quiet ticks (`--combat`). Combat motion is jerkier
  (median |acceleration| still 0.34 vs 0.00, flick 5.9 vs 3.5 deg/tick^2). Detection is the same within noise
  (holdout 74.1 / 77.1% vs 74.3 / 77.3%) with slightly fewer false alarms at the 0.3% setting (0.14 vs 0.17%);
  kept as the more principled reference for the Rust port.

## Model v4 in the GUI/CLI (2026-11-09)

The Rust `silent_aim` algorithm now runs model v4 (`models/silent_aim_model.json` = `ml/silent_aim_model_v4.json`,
exported by `ml/va_export2.py --traj=acc_3_0.3 --twarp=0.5`):
smoothing-spline counterfactual sampled at 5 sub-tick offsets (-0.5..+0.5 tick, closest point kept), legit-noise
scales measured on combat ticks, personal combat inertia (ratio^0.5), likelihood table and verdict thresholds
recalibrated (suspicious G >= 2.32, cheater G >= 5.30, GUI floor `min_cheater_G` 10 still applies), harm principle.
The previous model is kept as `silent_aim_model_v3_poly.json` (the code falls back to the polynomial if a model file
has no `spline` section).

* Parity: Rust vs Python on demo 15-02, 3,951 hitscan shots, max |difference| 1.7e-4.
* Speed: 17-min demo 0.6 s, all 11 MGE demos (~9 h) 16 s.
* 11 MGE demos: PowerPoint (known cheater) convicted G 19.1; the other 58 player-demos innocent; season (26 players
  with >= 30 hitscan shots, `va_season_merge.py`, harm rule applied): 25 innocent, 1 convicted.
* Self-test on demo 15-02: 5% of one player's hits snapped -> G 7.5 (v3: 7.0); 2% -> G 2.2.

## Combat motion statistics and empirical legit model (2026-11-09, `va_combat_stats.py`)

Combat ticks (+-11 around hitscan damage, damage tick +-2 excluded), 4 train demos, ~62k ticks. Spline residual
(closest point +-0.5 tick), degrees:

| mouse speed (deg/tick) | along: median / std / p99 | across: median / std / p99 |
|---|---|---|
| 0-0.25 | 0.02 / 0.07 / 0.29 | 0.00 / 0.05 / 0.14 |
| 1-2 | 0.10 / 0.26 / 1.12 | 0.10 / 0.16 / 0.59 |
| 2-4 | 0.20 / 0.54 / 2.30 | 0.13 / 0.19 / 0.71 |
| 6-10 | 0.68 / 1.77 / 6.49 | 0.19 / 0.30 / 1.30 |
| >= 10 | 1.06 / 3.12 / 12.7 | 0.26 / 0.53 / 2.50 |

Along-motion error grows with speed (timing slop), across-motion stays small: leaving the line sideways is what is
unnatural. Acceleration median / p99 (deg/tick^2): 0.0 / 0.7 still, 0.8 / 3.9 at 1-2, 4.7 / 19.6 at 6-10.

Tested: replacing the Student-t legit model by empirical combat densities (8 speed bins, Pareto tail beyond p99),
in along/across, horizontal/vertical, and along/across split by motion orientation. Holdout:
Student-t 74.1 / 77.1% caught at 0.1 / 0.3% (false 0.07 / 0.14%); best empirical 72.1 / 75.1% (false 0.07 / 0.24%).
Empirical gains on 1 deg snaps (+3) and hit fakes (+1.4) but loses 5 deg snaps (-8) and doubles false alarms at
0.3%. Horizontal/vertical axes are worse than along/across (the motion direction is the right basis).
Kept: Student-t along/across with combat scales (`H0_MODE='t'`); empirical code stays as an option (`--emp=`).

## Harm principle (Rust, 2026-11-09)

Only shots that DAMAGED another player can prosecute. A miss can still defend (negative evidence), but its
positive evidence is multiplied by the GUI parameter `miss_evidence_weight` (default 0). Flicking at walls or at
nobody is never proof. Each verdict reports `ignored_evidence_from_harmless_misses`; moments carry `harm`.
Result on 11 MGE demos: PowerPoint (known cheater) still convicted on hits alone (G 20.6 vs 10; 64.5 of his old
evidence came from misses and is now ignored); the other 58 player-demos innocent, none above G 2; the 5% hit
self-test still scores G 7.0 (suspicious at the default floor 10).

Rust sources are mirrored in `ml/demo_analysis_addons/` (the demo-analysis folder is not a git repo).

## Projectiles: perfect-silent check (`va_proj.py`, 2026-11-09)

A projectile aimbot (and pSilent) can fire along an angle the recorded eye angles never show. So instead of
looking for a snap, reconstruct the view angle that LAUNCHED the projectile and compare it with the recorded view.

* Data: demo-analysis algorithm `projectiles_to_csv` -> `dataset/projectiles/<demo>.csv` (spawn tick, launch
  velocity `m_vInitialVelocity`, spawn origin, owner handle, pipe type; plus every player's view on that tick).
* Fire setup ported from Amalgam `SDK::GetProjectileFireSetup` (SDK.cpp:908) and ProjectileSimulation.cpp:94-149:
  rocket spawn = shoot pos + f*23.5 + r*(12 | -12 flipped | 0 centerfire) + u*(-3 | +8 ducked), aimed at
  eye + f*2000 or the trace hit if beyond the 0.1 cutoff; grenade pipe = view angle, velocity f*speed + u*200 +-10.
* Only projectiles that HIT another player (path within 70 hu of the victim at the hurt tick); rocket jumps and
  self-damage are ignored. Stickies (pipe type 1/2) are excluded. Beggar's Bazooka spread: on hold.
* Legit tolerance (what a demo cannot tell us): wall distance 200-2000, crouch-transition eye height, flip/centerfire
  offset, and the firing command anywhere on the recorded path t-2..t (command batching).

Legit hits (11 MGE demos): rockets n=1051 median 0.07 deg, p99 0.36, max 2.19 (all > 1 deg are mid-flick);
grenade pipes n=297 median 0.41 (their +-10 unit spread), max 2.14. No perfect-silent projectile seen.

Simulated perfect silent (launch direction rotated, recorded view untouched), threshold = worst legit + 0.3 deg:

| snap | 3 deg | 5 deg | 10 deg |
|---|---|---|---|
| rockets | 3% | 27% | 88% |
| grenade pipes | 69% | 85% | 95% |

Rockets are weak only because the wall distance is unknown without the map: the convergence point can bend the
direction by several degrees. Fix: trace against the map (`demo-analysis/src/simulation/collision.rs` loads .bsp),
needs `mge_training_v8_beta4b.bsp` (not on disk after the reinstall). Latency: the shooter's command and the
projectile share one tick, so ping does not shift them (only batching, covered by t-2..t). Ping matters for WHERE
an aimbot would aim (target predicted from ~latency+interp earlier, Amalgam AimbotProjectile.cpp:1615): next step is
the aimed-at-predicted-intercept term with the latency searched over a window (e.g. 0-50 ticks), best fit kept.

## Open items

1. The real offset between the fire event and the recorded override is not measured (window +-2 ticks covers it;
   PowerPoint's excursions sit at shot+1 - worth anchoring at shot+1 once more cheater examples exist).
2. Python research scripts do not have the hitscan-weapon filter yet (they need the weapon per tick in the CSV).
3. Projectiles (anchor at the fire tick, target = victim at impact), multi-tick lingers, continuous aimbot
   (minigun/SMG), smooth/assist aimbot and triggerbot are not covered yet.
4. Explicit defence evidence (headshot/crit flag of the hurt event) is not logged yet.
5. One real cheater (PowerPoint) so far; all detection rates in the tables are against simulated silent aim.
