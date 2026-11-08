"""va_ar.py - data-fitted linear view-angle predictor (no network) for 4..10 ticks ahead.

One ridge regression per (axis, horizon, speed regime) on the last 12 per-tick angle deltas
of yaw and pitch plus a few enemy-geometry terms (bearing error now / at t+H, bearing
motion, pitch needed to hit the enemy's height). Targets are winsorized so flicks don't
dominate the fit. Fit on one demo, evaluated on a different demo.

    python va_ar.py train.csv test.csv [--stride 4]

stdlib only (no numpy on this python). Reuses loaders/geometry from va_predict.py.
"""
import math
import sys

import va_predict as vp

HS = vp.HORIZONS
NREG = 3
WIN_Y, WIN_P = 30.0, 15.0       # winsorize training targets (deg)


def speed3(s):
    return abs(s['hy'][-1] - s['hy'][-4]) / 3.0


def regime(s):
    v = speed3(s)
    return 0 if v < 0.5 else (1 if v < 2.0 else 2)


def clip(x, a):
    return max(-a, min(a, x))


def feats(s, H):
    hy, hp = s['hy'], s['hp']
    f = []
    for k in range(12):
        f.append(hy[-1 - k] - hy[-2 - k])
    for k in range(12):
        f.append(hp[-1 - k] - hp[-2 - k])
    eb0 = clip(vp.wrap(vp.bearing(s, 0) - hy[-1]), 90.0)
    ebH = clip(vp.wrap(vp.bearing(s, H) - hy[-1]), 90.0)
    pt = clip(vp.pitch_target(s, H) - hp[-1], 45.0)
    f += [eb0, ebH, ebH - eb0, pt,
          eb0 if abs(eb0) < 20 else 0.0,
          ebH if abs(ebH) < 20 else 0.0,
          pt if abs(pt) < 15 else 0.0,
          1.0]
    return f


def solve(A, b, lam):
    n = len(b)
    M = [row[:] + [b[i]] for i, row in enumerate(A)]
    for i in range(n - 1):                       # ridge, not on the bias (last col)
        M[i][i] += lam
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(M[r][c]))
        M[c], M[p] = M[p], M[c]
        pv = M[c][c] or 1e-12
        for r in range(c + 1, n):
            m = M[r][c] / pv
            if m:
                Mr, Mc = M[r], M[c]
                for k in range(c, n + 1):
                    Mr[k] -= m * Mc[k]
    w = [0.0] * n
    for i in range(n - 1, -1, -1):
        w[i] = (M[i][n] - sum(M[i][k] * w[k] for k in range(i + 1, n))) / (M[i][i] or 1e-12)
    return w


def fit_models(train):
    """-> {(axis, H, reg): weights}"""
    models = {}
    for H in HS:
        # one XtX per (H, reg); Xty per axis
        acc = {}
        for s in train:
            r = regime(s)
            x = feats(s, H)
            ty = clip(s['ty'][H] - s['hy'][-1], WIN_Y)
            tp = clip(s['tp'][H] - s['hp'][-1], WIN_P)
            n = len(x)
            a = acc.get(r)
            if a is None:
                a = acc[r] = ([[0.0] * n for _ in range(n)], [0.0] * n, [0.0] * n, [0])
            xtx, xyy, xyp, cnt = a
            cnt[0] += 1
            for i in range(n):
                xi = x[i]
                if xi == 0.0:
                    continue
                row = xtx[i]
                for j in range(i + 1):
                    row[j] += xi * x[j]
                xyy[i] += xi * ty
                xyp[i] += xi * tp
        for r, (xtx, xyy, xyp, cnt) in acc.items():
            n = len(xyy)
            for i in range(n):
                for j in range(i + 1, n):
                    xtx[i][j] = xtx[j][i]
            lam = 1e-3 * cnt[0]
            models[('y', H, r)] = solve(xtx, xyy, lam)
            models[('p', H, r)] = solve(xtx, xyp, lam)
    return models


def predict(models, s, H):
    r = regime(s)
    x = feats(s, H)
    wy = models.get(('y', H, r))
    wp = models.get(('p', H, r))
    dy = sum(a * b for a, b in zip(wy, x)) if wy else 0.0
    dp = sum(a * b for a, b in zip(wp, x)) if wp else 0.0
    return s['hy'][-1] + dy, vp.clampp(s['hp'][-1] + dp)


def pct(v, q):
    return v[min(len(v) - 1, int(len(v) * q))]


def report(name, errs):
    e = sorted(errs)
    n = len(e)
    if not n:
        return '%-9s n=0' % name
    return '%-9s mean=%.2f med=%.2f p90=%.2f p95=%.2f | <=1deg %.0f%%  <=2deg %.0f%%  <=5deg %.0f%%' % (
        name, sum(e) / n, e[n // 2], pct(e, .9), pct(e, .95),
        100.0 * sum(1 for x in e if x <= 1) / n, 100.0 * sum(1 for x in e if x <= 2) / n,
        100.0 * sum(1 for x in e if x <= 5) / n)


def main(argv):
    stride = 4
    files = []
    i = 0
    while i < len(argv):
        if argv[i] == '--stride':
            stride = int(argv[i + 1]); i += 2
        else:
            files.append(argv[i]); i += 1
    train = vp.build_samples(vp.load(files[0]), stride)
    test = vp.build_samples(vp.load(files[1]), 2)
    print('train %d samples (%s)   test %d samples (%s)' % (len(train), files[0].split('\\')[-1],
                                                           len(test), files[1].split('\\')[-1]))
    print('regimes (|yaw speed| deg/tick): 0:<0.5 tracking/still  1:0.5-2  2:>=2 flick/fast')
    K, g, _, _ = vp.fit(train[::4])
    print('baseline damped fit: K=%d g=%.2f' % (K, g))
    models = fit_models(train)
    for H in HS:
        print('\n=== H=%d ticks (%d ms), great-circle error (deg), held-out demo ===' % (H, round(H * 15)))
        res = {'hold': [], 'damped': [], 'AR': []}
        byreg = {0: [], 1: [], 2: []}
        for s in test:
            ty, tp = s['ty'][H], s['tp'][H]
            res['hold'].append(vp.gc_err(s['hy'][-1], s['hp'][-1], ty, tp))
            res['damped'].append(vp.gc_err(vp.pred_damped(s, H, 'hy', K, g),
                                           vp.clampp(vp.pred_damped(s, H, 'hp', K, g)), ty, tp))
            py, pp = predict(models, s, H)
            e = vp.gc_err(py, pp, ty, tp)
            res['AR'].append(e)
            byreg[regime(s)].append(e)
        for k in ('hold', 'damped', 'AR'):
            print(report(k, res[k]))
        for r, nm in ((0, 'still/tracking'), (1, 'medium'), (2, 'fast/flick')):
            print('  AR regime %d %-15s share=%2.0f%%  %s' % (r, nm, 100.0 * len(byreg[r]) / len(test),
                                                           report('', byreg[r]).strip()))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
