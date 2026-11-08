"""va_compare.py - repo's snap-and-return rule (demo-analysis teltta/angle_history) vs the stacked LLR.

Baseline rule, ported 1:1 (tick_window=4, max_delta_first_third=0.5, min_delta_second_third=10):
  for the current tick, find the nearest earlier tick (1..3 back) whose angle is within 0.5 deg of it,
  then flag if the tick(s) in the middle of that span are > 10 deg away (and a shot is near).
Both detectors are scored on the SAME real hits (false alarms) and the SAME injected head snaps
(detection), bucketed by how far the snap had to go and by whether the mouse was moving.

    python va_compare.py angles.csv events.csv
"""
import math
import random
import sys
from collections import defaultdict

import va_predict as vp
import va_silent as vs
import va_silent2 as v2
import va_llr as L


def angle_delta(a, b):
    return vp.gc_err(a[0], a[1], b[0], b[1])


def baseline(sd, t, max_end=0.5, min_mid=10.0, window=4):
    """True if the repo rule fires with current tick in t..t+window (shot assumed near)."""
    for cur in range(t, t + window + 1):
        a0 = sd.get(cur)
        if a0 is None:
            continue
        match = None
        for i in range(1, window):
            ap = sd.get(cur - i)
            if ap is not None and angle_delta(a0, ap) < max_end:
                match = i
                break
        if match is None:
            continue
        mid = (1 + match) // 2
        mids = [mid] + ([mid + 1] if (match - 1) % 2 else [])
        for m in mids:
            am = sd.get(cur - m)
            if am is not None and angle_delta(a0, am) > min_mid:
                return True
    return False


def main(argv):
    ser = vs.load_series(argv[0])
    pos = v2.load_pos(argv[0])
    hurt = v2.load_hurt(argv[1])
    _, fire, reset = vs.load_events(argv[1])
    rng = random.Random(3)
    near_rs, near_ev, hurt_by = defaultdict(set), defaultdict(set), defaultdict(set)
    for a, ts in reset.items():
        for t in ts:
            near_rs[a].update(range(t - vs.GUARD, t + vs.GUARD + 1))
    for (t, a, v) in hurt:
        near_ev[a].update(range(t - 8, t + 9))
        hurt_by[a].add(t)
    for a, ts in fire.items():
        for t in ts:
            near_ev[a].update(range(t - 8, t + 9))
    P = L.fit_scales(ser, near_ev, near_rs, fire, hurt_by)

    ev = []
    for (t, a, v) in hurt:
        if a in ser and v in ser and t not in near_rs[a]:
            x = L.llr_event(ser, pos, a, v, t, P)
            if x is not None:
                ev.append((a, v, t, x))
    Ls = sorted(x for *_, x in ev)
    thr = {fa: vs.q(Ls, 1 - fa) for fa in (0.01, 0.003, 0.001)}
    variants = [('repo rule (10 deg, 0.5 deg)', 0.5, 10.0), ('relaxed (5 deg, 1 deg)', 1.0, 5.0),
                ('very relaxed (3 deg, 2 deg)', 2.0, 3.0)]
    print('real hits: %d' % len(ev))
    print('false alarms on real hits:')
    for nm, me, mm in variants:
        n = sum(1 for a, v, t, _ in ev if baseline(ser[a], t, me, mm))
        print('  %-30s %4d of %d  (%.2f%%)' % (nm, n, len(ev), 100.0 * n / len(ev)))
    for fa in (0.01, 0.003, 0.001):
        print('  stacked LLR at FA %.1f%%           threshold %.2f' % (100 * fa, thr[fa]))

    # injected head snaps at real hits
    sizes = ((0, 2), (2, 5), (5, 10), (10, 20), (20, 400))
    cols = ['repo rule', 'relaxed', 'v.relaxed', 'LLR FA1%', 'LLR FA0.3%', 'LLR FA0.1%']
    tab = defaultdict(lambda: [0] * 7)           # key: (group, bucket) -> [n, hits...]
    pairs = [(a, v, t) for a, v, t, _ in ev]
    rng.shuffle(pairs)
    for a, v, t in pairs[:2000]:
        r0 = L.resid(ser[a], t)
        if r0 is None or t not in pos[a] or t not in pos[v]:
            continue
        hy, hp = v2.head_angles(pos[a][t], pos[v][t])
        tn = math.hypot(*v2.tan(vp.wrap(hy - r0[3]), hp - r0[4], r0[4]))
        old = L.inject_head(ser, pos, a, v, t, rng)
        if old is None:
            continue
        b = [baseline(ser[a], t, me, mm) for _, me, mm in variants]
        x = L.llr_event(ser, pos, a, v, t, P)
        ser[a][t] = old
        if x is None:
            continue
        row = b + [x > thr[0.01], x > thr[0.003], x > thr[0.001]]
        groups = []
        for k, (lo, hi) in enumerate(sizes):
            if lo <= tn < hi:
                groups.append(('size %d-%d deg' % (lo, hi)))
        groups.append('moving mouse' if r0[5] >= 1 else 'mouse still')
        groups.append('ALL')
        for g in groups:
            c = tab[g]
            c[0] += 1
            for j, h in enumerate(row):
                c[1 + j] += bool(h)
    print('\ndetection of an injected one-tick head snap at a real hit (%% detected):')
    print('%-18s %5s  ' % ('', 'n') + '  '.join('%-10s' % c for c in cols))
    order = ['ALL'] + ['size %d-%d deg' % b for b in sizes] + ['mouse still', 'moving mouse']
    for g in order:
        c = tab[g]
        if c[0]:
            print('%-18s %5d  ' % (g, c[0]) + '  '.join('%9.1f%%' % (100.0 * c[1 + j] / c[0]) for j in range(6)))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
