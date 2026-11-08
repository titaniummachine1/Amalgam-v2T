"""va_export.py - freeze the silent-aim model into one JSON for the Rust/GUI implementation.

Contents
  theta            tuned stacked-LLR parameters (va_params_hitscan_v3.json)
  scales           legit-noise scales (along, across) per speed regime, from the first train demo's quiet ticks
  poly_weights     2nd-order, +-3 tick gap-interpolation weights (offsets -3..-1, 1..3)
  lr_table         per-shot score -> calibrated log-likelihood-ratio (bin edges + values), train clean vs paired fakes
  verdict          player-level thresholds on G by number of shots, from bootstrapped CLEAN play:
                   suspicious = clean 99th pct, cheater = max(clean 99.9th pct, worst clean) + MARGIN  (padding for unseen data)

    python va_export.py params.json out.json  csv ev [csv ev ...]      (train demos; first one gives the scales)
"""
import json
import random
import sys

import va_tune as T
import va_traj as TR
import va_stress as VS
import va_risk as R
import va_player as PL

MARGIN = 2.0                                     # extra log-likelihood demanded beyond anything clean play produced
N_BINS = [50, 100, 200, 500, 1000, 2000, 5000, 10000]


def main(argv):
    params_path, out_path = argv[0], argv[1]
    pairs = list(zip(argv[2::2], argv[3::2]))
    th = VS.theta_from(params_path)
    S = T.scales_from(T.load_demo(*pairs[0]))
    rng = random.Random(12)
    lives = []
    for c, e in pairs:
        lives += R.demo_lives(c, e, th, S, rng)
    cal = PL.LRCal([x0 for lf in lives for (_, x0, _) in lf],
                   [x1 for lf in lives for (_, _, x1) in lf if x1 is not None])
    offs, w = TR.poly_weights(2, 3)
    verdict = []
    for n in N_BINS:
        reps = 300 if n <= 2000 else 120
        g = []
        r2 = random.Random(n)
        for _ in range(reps):
            xs = []
            while len(xs) < n:
                xs += [x0 for (_, x0, _) in r2.choice(lives)]
            g.append(PL.G_of([cal(x) for x in xs[:n]])[0])
        g.sort()
        sus = g[int(len(g) * 0.99)]
        che = max(g[min(len(g) - 1, int(len(g) * 0.999))], g[-1]) + MARGIN
        verdict.append({'shots': n, 'suspicious_G': round(sus, 4), 'cheater_G': round(che, 4), 'null_max_G': round(g[-1], 4)})
        print('n=%5d  clean G p50=%.2f p99=%.2f max=%.2f -> suspicious %.2f, cheater %.2f' % (n, g[len(g) // 2], sus, g[-1], sus, che), flush=True)
    model = {
        '_doc': 'Silent-aim stacked LLR model, exported by ml/va_export.py. See ml/SILENT_AIM.md.',
        'theta': {k: th[i] for i, k in enumerate(T.PNAMES)},
        'scales': {str(r): [S[r][0], S[r][1]] for r in range(4)},
        'regime_edges_deg_per_tick': [0.5, 2.0, 6.0],
        'extrap_g': 0.8,
        'poly_offsets': offs, 'poly_weights': w,
        'z_offsets': [68.0, 48.0, 5.0],
        'window_offsets': [-2, -1, 0, 1, 2],
        'lr_edges': cal.edges, 'lr_values': cal.llr,
        'pi_grid': PL.PI_GRID,
        'verdict': verdict, 'margin': MARGIN,
        'spawn_guard_ticks': 12, 'hit_max_lag_ticks': 2, 'miss_window_ticks': 4, 'nearest_max_dist': 2500.0,
    }
    json.dump(model, open(out_path, 'w'), indent=1)
    print('wrote', out_path)


if __name__ == '__main__':
    main(sys.argv[1:])
