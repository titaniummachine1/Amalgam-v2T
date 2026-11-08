"""va_traj.py - how well can we model the "no-snap" trajectory through a tick c?

The detector needs the view angle at c IF the player had not snapped. Tick c is never used in the
fit (it is the suspect), so this is gap interpolation from both sides. Candidates:
  damped        : current model, mean of past-damped and future-damped extrapolation (K=2, g=0.8)
  poly<o>_<h>   : joint least-squares polynomial of order o over h ticks on each side of c
                  (yaw unwrapped, pitch plain), evaluated at c
Scored by the angle error at ticks where nothing happened (no shot/damage/spawn nearby), per speed
regime. Smaller error on quiet ticks = narrower legit-noise = a snap that returns stands out more.

    python va_traj.py angles.csv events.csv
"""
import math
import sys
from collections import defaultdict

import va_predict as vp
import va_silent as vs
import va_silent2 as v2

_W = {}


def _solve(A, B):
    n = len(A)
    M = [A[i][:] + B[i][:] for i in range(n)]
    m = len(B[0])
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(M[r][c]))
        M[c], M[p] = M[p], M[c]
        pv = M[c][c]
        for k in range(c, n + m):
            M[c][k] /= pv
        for r in range(n):
            if r != c and M[r][c]:
                f = M[r][c]
                for k in range(c, n + m):
                    M[r][k] -= f * M[c][k]
    return [row[n:] for row in M]


def poly_weights(order, half):
    """weights w_j so that value at offset 0 = sum w_j * y(offset_j), offsets = +-1..+-half."""
    key = (order, half)
    if key not in _W:
        offs = [o for o in range(-half, half + 1) if o != 0]
        V = [[float(o) ** m for m in range(order + 1)] for o in offs]
        A = [[sum(V[j][a] * V[j][b] for j in range(len(offs))) for b in range(order + 1)] for a in range(order + 1)]
        # first row of (V^T V)^-1 V^T
        e0 = [[1.0 if i == 0 else 0.0] for i in range(order + 1)]
        x = _solve(A, e0)                       # (V^T V)^-1 e0
        w = [sum(x[a][0] * V[j][a] for a in range(order + 1)) for j in range(len(offs))]
        _W[key] = (offs, w)
    return _W[key]


def interp_poly(sd, c, order, half):
    """-> (yaw, pitch) at c from neighbours only, or None."""
    offs, w = poly_weights(order, half)
    ref = sd.get(c - 1)
    if ref is None:
        return None
    sy = sp = 0.0
    for o, wj in zip(offs, w):
        a = sd.get(c + o)
        if a is None:
            return None
        sy += wj * vp.wrap(a[0] - ref[0])
        sp += wj * a[1]
    return ref[0] + sy, max(-89.0, min(89.0, sp))


def spline_weights(order, half, sub=4):
    """Weights of the minimum-'order'-derivative-energy path (order 2 = min acceleration = cubic spline,
    order 3 = min jerk = quintic spline) through the ticks +-1..+-half, evaluated at the gap tick 0.
    The path is discretised at `sub` points per tick; solved once via the KKT system for unit inputs."""
    key = ('s', order, half, sub)
    if key in _W:
        return _W[key]
    offs = [o for o in range(-half, half + 1) if o != 0]
    N = 2 * half * sub + 1                              # fine samples, index of tick o = (o + half) * sub
    idx = {o: (o + half) * sub for o in offs}
    # difference operator rows of the given order on the fine grid
    coef = {2: [1.0, -2.0, 1.0], 3: [-1.0, 3.0, -3.0, 1.0]}[order]
    rows = []
    for i in range(N - len(coef) + 1):
        r = [0.0] * N
        for k, cf in enumerate(coef):
            r[i + k] = cf
        rows.append(r)
    H = [[sum(rw[a] * rw[b] for rw in rows) for b in range(N)] for a in range(N)]   # D^T D
    M = len(offs)
    K = [[0.0] * (N + M) for _ in range(N + M)]
    for a in range(N):
        for b in range(N):
            K[a][b] = 2.0 * H[a][b]
    for j, o in enumerate(offs):
        K[idx[o]][N + j] = 1.0
        K[N + j][idx[o]] = 1.0
    B = [[0.0] * M for _ in range(N + M)]
    for j in range(M):
        B[N + j][j] = 1.0                              # x(tick o_j) = unit input j
    X = _solve(K, B)
    w = [X[half * sub][j] for j in range(M)]           # fine index of tick 0
    _W[key] = (offs, w)
    return _W[key]


def smooth_weights(order, half, lam, sub=4):
    """Smoothing spline: minimise lam * energy(order) + sum_j (x(o_j) - y_j)^2 on the fine grid; the gap tick 0
    is not a data point. Linear in y -> weights at tick 0."""
    key = ('ss', order, half, lam, sub)
    if key in _W:
        return _W[key]
    offs = [o for o in range(-half, half + 1) if o != 0]
    N = 2 * half * sub + 1
    coef = {2: [1.0, -2.0, 1.0], 3: [-1.0, 3.0, -3.0, 1.0]}[order]
    H = [[0.0] * N for _ in range(N)]
    for i in range(N - len(coef) + 1):
        for a, ca in enumerate(coef):
            for b, cb in enumerate(coef):
                H[i + a][i + b] += lam * ca * cb * (sub ** (2 * order - 1))   # scale energy to tick units
    for o in offs:
        k = (o + half) * sub
        H[k][k] += 1.0
    B = [[0.0] * len(offs) for _ in range(N)]
    for j, o in enumerate(offs):
        B[(o + half) * sub][j] = 1.0
    X = _solve(H, B)
    w = [X[half * sub][j] for j in range(len(offs))]
    _W[key] = (offs, w)
    _W[key + ('full',)] = X           # weights for every sub-tick sample (time-warp / closest point)
    return _W[key]


def smooth_path(sd, c, order, half, lam, ks, sub=4):
    """Spline path samples at sub-tick offsets k/sub around the gap tick c (k in ks). -> list of (yaw, pitch)."""
    smooth_weights(order, half, lam, sub)
    offs = _W[('ss', order, half, lam, sub)][0]
    X = _W[('ss', order, half, lam, sub, 'full')]
    ref = sd.get(c - 1)
    if ref is None:
        return None
    vals = []
    for o in offs:
        a = sd.get(c + o)
        if a is None:
            return None
        vals.append((vp.wrap(a[0] - ref[0]), a[1]))
    out = []
    for k in ks:
        row = X[half * sub + k]
        sy = sum(row[j] * vals[j][0] for j in range(len(offs)))
        sp = sum(row[j] * vals[j][1] for j in range(len(offs)))
        out.append((ref[0] + sy, max(-89.0, min(89.0, sp))))
    return out


def interp_spline(sd, c, order, half, lam=None):
    offs, w = spline_weights(order, half) if lam is None else smooth_weights(order, half, lam)
    ref = sd.get(c - 1)
    if ref is None:
        return None
    sy = sp = 0.0
    for o, wj in zip(offs, w):
        a = sd.get(c + o)
        if a is None:
            return None
        sy += wj * vp.wrap(a[0] - ref[0])
        sp += wj * a[1]
    return ref[0] + sy, max(-89.0, min(89.0, sp))


def interp_damped(sd, c):
    pre1, pre3, post1, post3 = sd.get(c - 1), sd.get(c - 3), sd.get(c + 1), sd.get(c + 3)
    if None in (pre1, pre3, post1, post3):
        return None
    fy, fp = vs.extrap(pre1, pre3)
    by, bp = vs.extrap(post1, post3)
    return fy + vp.wrap(by - fy) / 2.0, (fp + bp) / 2.0


def estimator(name):
    if name == 'damped':
        return lambda sd, c: interp_damped(sd, c)
    if name.startswith('acc') or name.startswith('jerk'):      # acc_3 = min-acceleration spline +-3, jerk_4 ...
        parts = name.split('_')                                 # acc_4_0.1 = smoothing spline, lambda 0.1
        kind, h = parts[0], int(parts[1])
        lam = float(parts[2]) if len(parts) > 2 else None
        return lambda sd, c: interp_spline(sd, c, 2 if kind == 'acc' else 3, h, lam)
    o, h = name[4:].split('_')
    return lambda sd, c: interp_poly(sd, c, int(o), int(h))


def main(argv):
    ser = vs.load_series(argv[0])
    hurt, fire, reset = vs.load_events(argv[1])
    near = defaultdict(set)
    for d in (hurt, fire):
        for a, ts in d.items():
            for t in ts:
                near[a].update(range(t - 8, t + 9))
    for a, ts in reset.items():
        for t in ts:
            near[a].update(range(t - vs.GUARD, t + vs.GUARD + 1))
    if '--splines' in argv:
        argv = [a for a in argv if a != '--splines']
        names = ['poly2_3', 'acc_2', 'jerk_3'] + ['%s_%d_%g' % (k, h, l) for k in ('acc', 'jerk') for h in (3, 4)
                                                  for l in (0.03, 0.3, 3.0)]
    else:
        names = ['damped'] + ['poly%d_%d' % (o, h) for o in (1, 2, 3) for h in (2, 3, 4, 6)]
    # common tick set: all estimators must be defined (needs +-6 neighbours)
    ticks = []
    for sid, sd in ser.items():
        for t in sorted(sd)[::3]:
            if t in near[sid]:
                continue
            if all((t + o) in sd for o in range(-6, 7)):
                ticks.append((sid, t))
    print('quiet ticks with full +-6 context: %d' % len(ticks))
    res = {n: defaultdict(list) for n in names}
    for sid, t in ticks:
        sd = ser[sid]
        v = vp.gc_err(sd[t - 1][0], sd[t - 1][1], sd[t + 1][0], sd[t + 1][1]) / 2.0
        reg = vs.regime(v)
        for n in names:
            p = estimator(n)(sd, t)
            if p:
                res[n][reg].append(vp.gc_err(sd[t][0], sd[t][1], p[0], p[1]))
    print('\ngap-interpolation error (deg) at quiet ticks: median / p95 / p99 per speed regime')
    print('%-10s ' % 'model' + ' | '.join('%-22s' % vs.RNAME[r] for r in range(4)))
    for n in names:
        cells = []
        for r in range(4):
            v = res[n][r]
            cells.append('%5.3f /%5.2f /%5.2f' % (vs.q(v, .5), vs.q(v, .95), vs.q(v, .99)))
        print('%-10s ' % n + ' | '.join(cells))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
