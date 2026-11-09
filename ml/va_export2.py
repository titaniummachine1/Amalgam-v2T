"""va_export2.py - freeze the v4 silent-aim model (spline + closest point + combat scales + combat inertia) for Rust.

Model v4 = va_export.py's fields plus:
  spline        smoothing-spline (min acceleration, +-3 ticks, lambda 0.3, 4 samples/tick) weight rows for the
                sub-tick offsets k = -2..2 (+-0.5 tick); the detector takes the row closest to the observed angle
  scales        legit-noise (along, across) per regime measured on COMBAT ticks (+-11 around hitscan damage)
  inertia       population median |angular acceleration| per regime on combat ticks, gamma, clamp, min samples
  lr table / verdict thresholds recalibrated for this model

    python va_export2.py --traj=acc_3_0.3 --twarp=0.5 params.json out.json csv ev [csv ev ...]
"""
import json
import random
import sys

import va_llr as L
import va_tune as T
import va_traj as TR
import va_stress as VS
import va_risk as R
import va_player as PL
import va_inertia as IN

MARGIN = 2.0
N_BINS = [50, 100, 200, 500, 1000, 2000, 5000, 10000]
GAMMA = 0.5
ORDER, HALF, LAM, SUB = 2, 3, 0.3, 4


def main(argv):
    argv = [a for a in argv if not a.startswith('--')]
    assert L.TRAJ == 'acc_3_0.3' and abs(L.TWARP - 0.5) < 1e-9, 'run with --traj=acc_3_0.3 --twarp=0.5'
    params_path, out_path = argv[0], argv[1]
    pairs = list(zip(argv[2::2], argv[3::2]))
    th = VS.theta_from(params_path)
    T.SCALE_SOURCE = 'combat'
    IN.COMBAT = True
    T.GAMMA = GAMMA
    demos = [T.load_demo(c, e) for c, e in pairs]
    S = T.scales_from(demos[0])
    pop = IN.population(demos)
    R.INERTIA_POP = pop
    print('combat scales:', {r: (round(S[r][0], 4), round(S[r][1], 4)) for r in S}, flush=True)
    print('population accel medians:', pop, flush=True)
    rng = random.Random(12)
    lives = []
    for c, e in pairs:
        lives += R.demo_lives(c, e, th, S, rng)
    cal = PL.LRCal([x0 for lf in lives for (_, x0, _) in lf],
                   [x1 for lf in lives for (_, _, x1) in lf if x1 is not None])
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
        verdict.append({'shots': n, 'suspicious_G_raw': round(g[int(len(g) * 0.99)], 4),
                        'cheater_G_raw': round(max(g[min(len(g) - 1, int(len(g) * 0.999))], g[-1]) + MARGIN, 4)})
        print('n=%5d  clean G p99=%.2f max=%.2f' % (n, g[int(len(g) * .99)], g[-1]), flush=True)
    sus = max(v['suspicious_G_raw'] for v in verdict)
    che = max(v['cheater_G_raw'] for v in verdict)
    for v in verdict:                                   # flattened over shot counts = conservative padding
        v['suspicious_G'], v['cheater_G'] = sus, che
    TR.smooth_weights(ORDER, HALF, LAM, SUB)
    offs = TR._W[('ss', ORDER, HALF, LAM, SUB)][0]
    X = TR._W[('ss', ORDER, HALF, LAM, SUB, 'full')]
    rows = {str(k): [X[HALF * SUB + k][j] for j in range(len(offs))] for k in range(-2, 3)}
    model = {
        '_doc': 'Silent-aim model v4 (spline + closest point + combat scales + combat inertia), ml/va_export2.py. '
                'See ml/SILENT_AIM.md.',
        'version': 4,
        'theta': {k: th[i] for i, k in enumerate(T.PNAMES)},
        'scales': {str(r): [S[r][0], S[r][1]] for r in range(4)},
        'scale_source': 'combat +-11 ticks around hitscan damage, damage tick +-2 excluded',
        'regime_edges_deg_per_tick': [0.5, 2.0, 6.0],
        'extrap_g': 0.8,
        'spline': {'order': ORDER, 'half': HALF, 'lambda': LAM, 'sub': SUB, 'offsets': offs, 'rows': rows},
        'inertia': {'gamma': GAMMA, 'pop_median_accel': {str(r): pop[r] for r in pop}, 'clamp': [0.4, 3.0],
                    'min_samples': IN.MIN_N, 'combat_win': 11, 'combat_skip': 2},
        'z_offsets': [68.0, 48.0, 5.0],
        'window_offsets': [-2, -1, 0, 1, 2],
        'lr_edges': cal.edges, 'lr_values': cal.llr,
        'pi_grid': PL.PI_GRID,
        'verdict': verdict, 'margin': MARGIN,
        'verdict_note': 'thresholds flattened to the max over shot-count bins (conservative padding)',
        'spawn_guard_ticks': 12, 'hit_max_lag_ticks': 2, 'miss_window_ticks': 4, 'nearest_max_dist': 2500.0,
    }
    json.dump(model, open(out_path, 'w'), indent=1)
    print('suspicious G %.2f, cheater G %.2f; wrote %s' % (sus, che, out_path))


if __name__ == '__main__':
    main(sys.argv[1:])
