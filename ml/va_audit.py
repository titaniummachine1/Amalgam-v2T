"""va_audit.py - are the "false alarms" really false?  Audit the highest-scoring REAL hitscan hits.

The real hits were assumed legit when calibrating. TF2 pubs/MGE contain cheaters, so:
  1. per player: hits above threshold vs expectation (binomial), and the share of strong evidence
  2. alternative null: shots that MISSED (a snapping aimbot fires when it will hit, so misses are mostly
     unsnapped), scored against the nearest opponent -> tail rates of hits vs misses
  3. the top-N events with the raw angle sequence around the shot, to judge by eye

    python va_audit.py params.json demo1.csv demo1_ev.csv [demo2.csv demo2_ev.csv ...]
"""
import json
import math
import sys
from collections import defaultdict

import va_predict as vp
import va_silent2 as v2
import va_llr as L
import va_tune as T


def theta_from(path):
    j = json.load(open(path))
    th = list(T.THETA0)
    th[0], th[1], th[2], th[3] = j['nu'], j['kappa'], j['floor'], j['wfb']
    th[4], th[5], th[6] = j['sigma_head'], j['sigma_chest'], j['sigma_feet']
    th[7], th[8] = j['logit_weight_head'], j['logit_weight_chest']
    if 'logit_weight_generic' in j:
        th[14], th[15] = j['logit_weight_generic'], j['generic_radius']
    return th


def binom_tail(k, n, p):
    if k <= 0:
        return 1.0
    p = min(max(p, 1e-12), 1 - 1e-12)
    return min(1.0, sum(math.exp(math.lgamma(n + 1) - math.lgamma(i + 1) - math.lgamma(n - i + 1)
                                 + i * math.log(p) + (n - i) * math.log(1 - p)) for i in range(k, n + 1)))


def nearest_opponent(d, a, c, maxd=2500.0):
    pa = d.pos[a].get(c)
    if pa is None:
        return None
    best, bd = None, maxd * maxd
    for o in d.ser:
        if o == a or c not in d.pos[o]:
            continue
        q = d.pos[o][c]
        dd = (q[0] - pa[0]) ** 2 + (q[1] - pa[1]) ** 2
        if dd < bd:
            best, bd = o, dd
    return best


def main(argv):
    th = theta_from(argv[0])
    pairs = [(argv[i], argv[i + 1]) for i in range(1, len(argv), 2)]
    demos = [(p[0].split('__')[-1][:5], T.load_demo(*p)) for p in pairs]
    S = T.scales_from(demos[0][1])

    hits, misses = [], []
    for tag, d in demos:
        hurt_by = defaultdict(set)
        for (t, a, v) in d.hurt:
            hurt_by[a].add(t)
        for (a, v, t, f, cls) in T.shots(d):
            if cls != 0:
                continue
            rec = T.record(d, a, v, t, f)
            if rec:
                hits.append((T.llr_rec(rec, th, S, 0), tag, d, a, v, t, f))
        for a, fs in d.fires.items():
            for f in fs[::2]:
                if a not in d.ser or f not in d.ser[a] or f in d.near_rs[a]:
                    continue
                if any((f + o) in hurt_by[a] for o in range(-4, 5)):
                    continue
                v = nearest_opponent(d, a, f)
                if v is None:
                    continue
                rec = T.record(d, a, v, f, f)
                if rec:
                    misses.append(T.llr_rec(rec, th, S, 0))
    hl = sorted(h[0] for h in hits)
    ml = sorted(misses)
    print('hitscan hits scored: %d ; missed shots scored (null #2): %d' % (len(hl), len(ml)))
    print('LLR tail comparison  (p50 / p90 / p99 / p99.9):')
    for nm, v in (('hits  ', hl), ('misses', ml)):
        print('  %s  %.1f / %.1f / %.1f / %.1f' % (nm, v[len(v) // 2], v[int(len(v) * .9)], v[int(len(v) * .99)], v[int(len(v) * .999)]))
    thr_h = hl[int(len(hl) * 0.997)]
    thr_m = ml[int(len(ml) * 0.997)]
    print('thresholds at 0.3%%: from hits %.2f ; from misses %.2f' % (thr_h, thr_m))
    print('share of HITS above the miss-based 0.3%% threshold: %.2f%%  (a clean legit population would give ~0.3%%)' % (
        100.0 * sum(1 for x in hl if x > thr_m) / len(hl)))

    per = defaultdict(lambda: [0, 0, 0, 0.0])
    for x, tag, d, a, v, t, f in hits:
        r = per[(tag, a)]
        r[0] += 1
        r[1] += x > thr_m
        r[2] += x > 8.0
        r[3] = max(r[3], x)
    print('\nper player (miss-based threshold %.2f, expected rate 0.3%%):' % thr_m)
    print('  demo  steamid64           hits  above  p-value   strong(>8)  max LLR')
    for (tag, a), (n, k, s8, mx) in sorted(per.items(), key=lambda kv: binom_tail(kv[1][1], kv[1][0], 0.003))[:10]:
        print('  %-5s %-18d %5d  %5d  %.1e  %6d     %.1f' % (tag, a, n, k, binom_tail(k, n, 0.003), s8, mx))

    print('\ntop 12 real hits (angle deltas relative to the tick 3 before the shot; * = shot tick):')
    for x, tag, d, a, v, t, f in sorted(hits, key=lambda h: -h[0])[:12]:
        sd = d.ser[a]
        r0 = L.resid(sd, f)
        if r0 is None:
            continue
        e, uh, nh, ty, tp, reg, dfb = r0
        hy, hp = v2.head_angles(d.pos[a][f], d.pos[v][t])
        thv = v2.tan(vp.wrap(hy - ty), hp - tp, tp)
        dact = math.hypot(e[0] - thv[0], e[1] - thv[1])
        base = sd[f - 3]
        seq = ' '.join('%s(%+.1f,%+.1f)' % ('*' if k == 0 else '', vp.wrap(sd[f + k][0] - base[0]), sd[f + k][1] - base[1])
                        for k in range(-3, 4))
        print('  LLR %5.1f  %s %d tick %d | traj->head %.1f deg, override %.1f deg, lands %.1f deg from head, speed %s' % (
            x, tag, a, f, math.hypot(*thv), math.hypot(*e), dact, ['still', 'medium', 'fast', 'flick'][reg]))
        print('      yaw/pitch deltas: ' + seq)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
