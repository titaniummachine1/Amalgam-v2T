"""va_overshoot.py - the overshoot test: crosshair sweeps over the head, keeps going, and when it is d degrees past
the head a fake silent aimbot snaps back onto the head for ONE tick, then the real trajectory continues.

Crossing  : tick t0 where the crosshair is within CROSS_DEG of the nearest opponent's head while the mouse moves
            (>= 0.5 deg/tick).
Boundary  : for d in (1, 5, 10, 20): the first tick after t0 (within 40 ticks) where the distance to the head reaches
            d while still growing (moving away). That tick is scored untouched AND with the one-tick head snap.
Thresholds: from untouched boundary ticks of the TRAIN demos (the natural null for this situation), FA 0.1 / 0.3 / 1%.
GitHub rule (teltta/angle_history) scored on the same ticks.

    python va_overshoot.py params.json --train csv ev [...] --test csv ev [...]
"""
import math
import random
import sys
from collections import defaultdict

import va_predict as vp
import va_silent2 as v2
import va_tune as T
import va_compare as VC
import va_stress as VS
import va_audit as VA

CROSS_DEG = 1.5
BOUNDS = (1.0, 5.0, 10.0, 20.0)


def head_dist(d, a, v, t):
    sa, pa, pv = d.ser[a].get(t), d.pos[a].get(t), d.pos[v].get(t)
    if sa is None or pa is None or pv is None:
        return None
    hy, hp = v2.head_angles(pa, pv)
    return vp.gc_err(sa[0], sa[1], hy, hp)


def boundary_ticks(d, rng):
    """-> list of (a, v, tick, bound) for real overshoots."""
    out = []
    for a, sd in d.ser.items():
        ticks = sorted(sd)
        last_used = -10 ** 9
        for t0 in ticks[::2]:
            if t0 - last_used < 60 or t0 in d.near_rs[a]:
                continue
            v = VA.nearest_opponent(d, a, t0)
            if v is None:
                continue
            d0 = head_dist(d, a, v, t0)
            p1, p0 = sd.get(t0 + 1), sd.get(t0 - 1)
            if d0 is None or d0 > CROSS_DEG or p1 is None or p0 is None:
                continue
            if vp.gc_err(p1[0], p1[1], p0[0], p0[1]) / 2.0 < 0.5:
                continue                               # must be sweeping, not resting on the head
            prev = d0
            found = {}
            for t in range(t0 + 1, t0 + 41):
                dt = head_dist(d, a, v, t)
                if dt is None or t in d.near_rs[a]:
                    break
                for b in BOUNDS:
                    if b not in found and dt >= b and prev < b and dt > prev:
                        found[b] = t
                prev = dt
            if found:
                last_used = t0
                for b, t in found.items():
                    out.append((a, v, t, b))
    return out


def score(d, a, v, t, th, S):
    rec = T.record(d, a, v, t, t)
    return T.llr_rec(rec, th, S, 0) if rec else None


def evaluate_demo(d, th, S, rng, with_fake=True):
    rows = []
    for (a, v, t, b) in boundary_ticks(d, rng):
        sd = d.ser[a]
        if any((t + o) not in sd for o in range(-3, 5)):
            continue
        x0 = score(d, a, v, t, th, S)
        if x0 is None:
            continue
        g0 = VC.baseline(sd, t)
        x1 = g1 = None
        if with_fake:
            ang = VS.point_angle(d, a, v, t, t, 68.0, 0.3, rng)
            if ang is not None:
                old = sd[t]
                sd[t] = ang
                x1 = score(d, a, v, t, th, S)
                g1 = VC.baseline(sd, t)
                sd[t] = old
        rows.append((b, x0, x1, g0, g1))
    return rows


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
    rng = random.Random(41)
    trd = [T.load_demo(c, e) for c, e in tr]
    S = T.scales_from(trd[0])
    null = defaultdict(list)
    for d in trd:
        for (b, x0, _, _, _) in evaluate_demo(d, th, S, rng, with_fake=False):
            null[b].append(x0)
    allnull = sorted(x for v in null.values() for x in v)
    fas = (0.001, 0.003, 0.01)
    thr = [allnull[min(len(allnull) - 1, int(len(allnull) * (1 - f)))] for f in fas]
    print('train: %d untouched overshoot boundary ticks (by bound: %s)' % (
        len(allnull), ', '.join('%g deg: %d' % (b, len(null[b])) for b in BOUNDS)))
    print('thresholds from untouched overshoots: FA 0.1%% = %.2f  0.3%% = %.2f  1%% = %.2f' % tuple(thr))

    rows = []
    for c, e in te:
        rows += evaluate_demo(T.load_demo(c, e), th, S, rng)
    print('\ntest demo(s): %d overshoot boundary ticks, each scored untouched and with a one-tick snap back onto the head' % len(rows))
    print('  %-22s %5s | %-26s | %-26s | %s' % ('snap back from', 'n', 'untouched flagged @.1/.3/1%',
                                               'fake caught @.1/.3/1%', 'GitHub rule untouched / fake'))
    for b in BOUNDS:
        rb = [r for r in rows if r[0] == b and r[2] is not None]
        if not rb:
            continue
        n = len(rb)
        cl = ['%4.1f%%' % (100.0 * sum(1 for r in rb if r[1] > t_) / n) for t_ in thr]
        fk = ['%5.1f%%' % (100.0 * sum(1 for r in rb if r[2] > t_) / n) for t_ in thr]
        g0 = 100.0 * sum(1 for r in rb if r[3]) / n
        g1 = 100.0 * sum(1 for r in rb if r[4]) / n
        print('  %-22s %5d | %-26s | %-26s | %.1f%% / %.1f%%' % ('%g deg past the head' % b, n, ' '.join(cl), ' '.join(fk), g0, g1))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
