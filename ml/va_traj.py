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
