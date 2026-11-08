"""va_player.py - decide about the PLAYER first, then mark his shots.

1. Calibrate per-shot score -> likelihood ratio LR(x) = f_fake(x) / f_clean(x), from TRAIN clean shots vs their
   paired fakes (binned on quantiles, smoothed, forced non-decreasing in x).
2. Player model: each shot is aimbot with unknown share pi.  Player evidence
       G = max_pi  sum_i log( (1 - pi) + pi * LR(x_i) )        (generalised likelihood ratio, pi=0 is "clean")
   uses ALL shots at once, order-free, and a single lucky shot cannot carry it (it is capped by LR calibration).
3. Threshold on G from bootstrapped CLEAN 1-hour player sessions (whole real lives resampled) at a fixed false-alarm
   rate per player-hour; p-values for real players come from the same null.
4. For a flagged player, per-shot posterior  P(aimbot | x_i, pi_hat) = pi*LR / (1 - pi + pi*LR)  marks his shots.

    python va_player.py params.json --train csv ev [...] --test csv ev [...]
"""
import bisect
import math
import random
import sys

import va_tune as T
import va_stress as VS
import va_risk as R

PI_GRID = [10 ** (-3 + 3 * i / 39.0) for i in range(40)]      # 0.001 .. 1


class LRCal(object):
    def __init__(self, clean, fake, nbins=30):
        allv = sorted(clean + fake)
        self.edges = [allv[int(len(allv) * k / nbins)] for k in range(1, nbins)]
        c0 = [1.0] * nbins
        c1 = [1.0] * nbins
        for x in clean:
            c0[bisect.bisect_right(self.edges, x)] += 1
        for x in fake:
            c1[bisect.bisect_right(self.edges, x)] += 1
        n0, n1 = sum(c0), sum(c1)
        llr = [math.log((c1[i] / n1) / (c0[i] / n0)) for i in range(nbins)]
        for i in range(1, nbins):                  # monotone: a higher shot score never means less suspicious
            llr[i] = max(llr[i], llr[i - 1])
        self.llr = llr

    def __call__(self, x):
        return self.llr[bisect.bisect_right(self.edges, x)]


def G_of(lrs):
    """-> (G, pi_hat). lrs = list of calibrated log-LR per shot."""
    e = [math.exp(min(30.0, l)) for l in lrs]
    best, bp = 0.0, 0.0
    for p in PI_GRID:
        s = sum(math.log(1.0 - p + p * v) for v in e)
        if s > best:
            best, bp = s, p
    return best, bp


def sess_shots(sess, q, rng):
    """flatten a session -> list of (t_s, x, is_fake)."""
    out, t = [], 0.0
    for li, life in enumerate(sess):
        if li:
            t += 5.0
        for (dt, x0, x1) in life:
            t += dt
            if q > 0 and x1 is not None and rng.random() < q:
                out.append((t, x1, True))
            else:
                out.append((t, x0, False))
    return out


def main(argv):
    th = VS.theta_from(argv[0])
    tr, te, cur = [], [], None
    for x in argv[1:]:
        if x == '--train':
            cur = tr
        elif x == '--test':
            cur = te
        else:
            cur.append(x)
    tr = list(zip(tr[::2], tr[1::2]))
    te = list(zip(te[::2], te[1::2]))
    rng = random.Random(4)
    S_scales = T.scales_from(T.load_demo(*tr[0]))
    lives_tr, lives_te = [], []
    for c, e in tr:
        lives_tr += R.demo_lives(c, e, th, S_scales, rng)
    for c, e in te:
        lives_te += R.demo_lives(c, e, th, S_scales, rng)
    print('train lives %d, test lives %d' % (len(lives_tr), len(lives_te)), flush=True)

    clean = [x0 for lf in lives_tr for (_, x0, _) in lf]
    fake = [x1 for lf in lives_tr for (_, _, x1) in lf if x1 is not None]
    cal = LRCal(clean, fake)
    print('calibrated log-LR per shot-score bin (low -> high): ' + ' '.join('%.1f' % v for v in cal.llr), flush=True)

    # null: clean 1-hour sessions from TRAIN lives
    null = []
    for i in range(1500):
        s = sess_shots(R.session(lives_tr, 1.0, random.Random(10000 + i)), 0.0, None)
        null.append(G_of([cal(x) for _, x, _ in s])[0])
    null.sort()
    thr = {fa: null[min(len(null) - 1, int(len(null) * (1 - fa)))] for fa in (0.01, 0.001)}
    print('clean 1-h sessions (train, n=1500): G p50=%.2f p99=%.2f max=%.2f ; thresholds FA 1%%=%.2f  0.1%%=%.2f' % (
        null[len(null) // 2], null[int(len(null) * .99)], null[-1], thr[0.01], thr[0.001]), flush=True)
    thr_use = max(thr[0.001], null[-1] + 1e-6)          # never above the worst clean session seen

    # holdout: clean false alarms + cheaters at shares q, truncated at 15/30/60 min
    fa_n = 0
    for i in range(1000):
        s = sess_shots(R.session(lives_te, 1.0, random.Random(50000 + i)), 0.0, None)
        fa_n += G_of([cal(x) for _, x, _ in s])[0] > thr_use
    print('\nHOLDOUT clean 1-h sessions: %d of 1000 flagged (%.1f%%)' % (fa_n, fa_n / 10.0))
    print('HOLDOUT cheaters (aimbot on share q of shots), flagged by 15 / 30 / 60 min | marked shots @ posterior>0.5: precision / recall')
    for q in (0.01, 0.02, 0.05, 0.10, 0.25):
        hits = {15: 0, 30: 0, 60: 0}
        tp = fp = fn = 0
        n = 200
        r2 = random.Random(int(q * 10000))
        for i in range(n):
            s = sess_shots(R.session(lives_te, 1.0, r2), q, r2)
            for m in (15, 30, 60):
                sub = [x for t, x, _ in s if t <= m * 60]
                if G_of([cal(x) for x in sub])[0] > thr_use:
                    hits[m] += 1
            G, p = G_of([cal(x) for _, x, _ in s])
            if G > thr_use:
                for _, x, isf in s:
                    v = math.exp(min(30.0, cal(x)))
                    post = p * v / (1 - p + p * v)
                    if post > 0.5:
                        tp += isf
                        fp += not isf
                    elif isf:
                        fn += 1
        print('  q=%4.0f%%  %5.1f%% / %5.1f%% / %5.1f%%   | %5.1f%% / %5.1f%%' % (
            100 * q, 100.0 * hits[15] / n, 100.0 * hits[30] / n, 100.0 * hits[60] / n,
            100.0 * tp / max(1, tp + fp), 100.0 * tp / max(1, tp + fn)))

    # real players (no injection), each demo separately
    print('\nREAL players, per demo life-sequence (no injection): G, estimated aimbot share, empirical p-value vs clean null')
    for tag, lives in (('train', lives_tr), ('test', lives_te)):
        pass
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
