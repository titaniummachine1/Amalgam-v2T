"""va_combat_stats.py - statistics of view-angle motion DURING COMBAT (+-11 ticks around hitscan damage the player
dealt, damage tick +-2 excluded): angular acceleration, jerk, and the residual of the spline counterfactual
(closest point within +-0.5 tick), split along / across the mouse motion, per speed bin.

    python va_combat_stats.py --traj=acc_3_0.3 --twarp=0.5 csv ev [csv ev ...]
"""
import math
import sys
from collections import defaultdict

import va_predict as vp
import va_silent2 as v2
import va_llr as L
import va_tune as T

SPEED_BINS = [(0, 0.25), (0.25, 0.5), (0.5, 1), (1, 2), (2, 4), (4, 6), (6, 10), (10, 999)]


def stats(v):
    if not v:
        return None
    v = sorted(v)
    n = len(v)
    mean = sum(v) / n
    sd = math.sqrt(sum((x - mean) ** 2 for x in v) / n)
    q = lambda p: v[min(n - 1, int(n * p))]
    return n, q(.5), mean, sd, q(.9), q(.99), q(.999)


def main(argv):
    pairs = [(a, b) for a, b in zip([x for x in argv if not x.startswith('--')][::2],
                                    [x for x in argv if not x.startswith('--')][1::2])]
    acc = defaultdict(list)
    jerk = defaultdict(list)
    ral = defaultdict(list)
    rac = defaultdict(list)
    for c, e in pairs:
        d = T.load_demo(c, e)
        dmg = T.hitscan_damage_ticks(d)
        for a, sd in d.ser.items():
            for t in T.combat_ticks(d, a, dmg):
                pts = [sd.get(t + k) for k in (-2, -1, 0, 1, 2)]
                if None in pts:
                    continue
                v = vp.gc_err(pts[1][0], pts[1][1], pts[3][0], pts[3][1]) / 2.0
                b = next(i for i, (lo, hi) in enumerate(SPEED_BINS) if lo <= v < hi)
                tp = pts[2][1]
                d2 = v2.tan(vp.wrap(pts[3][0] - 2 * pts[2][0] + pts[1][0]), pts[3][1] - 2 * pts[2][1] + pts[1][1], tp)
                d3 = v2.tan(vp.wrap(pts[4][0] - 3 * pts[3][0] + 3 * pts[2][0] - pts[1][0]),
                            pts[4][1] - 3 * pts[3][1] + 3 * pts[2][1] - pts[1][1], tp)
                acc[b].append(math.hypot(*d2))
                jerk[b].append(math.hypot(*d3))
                r = L.resid(sd, t)
                if r:
                    ev, uh, nh = r[0], r[1], r[2]
                    ral[b].append(abs(ev[0] * uh[0] + ev[1] * uh[1]))
                    rac[b].append(abs(ev[0] * nh[0] + ev[1] * nh[1]))
    for title, src in (('angular acceleration |second difference| (deg/tick^2)', acc),
                       ('angular jerk |third difference| (deg/tick^3)', jerk),
                       ('spline residual ALONG the motion (deg)', ral),
                       ('spline residual ACROSS the motion (deg)', rac)):
        print('\n%s, combat ticks:' % title)
        print('  %-14s %7s %7s %7s %7s %7s %7s %7s' % ('mouse speed', 'n', 'median', 'mean', 'std', 'p90', 'p99', 'p99.9'))
        for i, (lo, hi) in enumerate(SPEED_BINS):
            s = stats(src[i])
            if s:
                lab = ('%g-%g' % (lo, hi)) if hi < 999 else ('>=%g' % lo)
                print('  %-14s %7d %7.3f %7.3f %7.3f %7.3f %7.3f %7.3f' % ((lab,) + s))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
