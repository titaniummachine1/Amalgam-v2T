"""va_stress.py - stress-test the tuned hitscan silent-aim detector with harder injected situations.

Thresholds are fixed on the TRAIN demo's real hitscan hits (FA 0.3 / 1 / 2 %), scenarios are injected into the
real hitscan hits of the VALIDATION demos at the shot tick (the tick the damage lands):

  perfect head / chest / sloppy      one-tick override onto the victim (noise 0.3 / 0.8 / 1.5 deg)
  fixed snap of m deg                 one-tick spike of exactly m deg in a RANDOM direction (not at the target)
  overshot, head behind the motion    real hits where the head lies 1-8 deg behind the mouse motion -> head snap
  far head (>= 10 deg away)           real hits where the trajectory is >= 10 deg from the head -> head snap
  head far + during a flick           same, speed >= 2 deg/tick
  stall k ticks                       override held for k ticks (aimbot waiting for hit confirmation)

    python va_stress.py params.json train.csv train_ev.csv val1.csv val1_ev.csv [val2.csv val2_ev.csv ...]
"""
import json
import math
import random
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
    else:                               # v1 params had no generic component: switch it off
        th[14] = -30.0
    return th


def ang_from_tangent(ty, tp, dx, dy):
    return (ty + dx / max(0.2, math.cos(math.radians(tp))), max(-89.0, min(89.0, tp + dy)))


def point_angle(d, a, v, t, c, zoff, sigma, rng):
    pa, pv = d.pos[a].get(c), d.pos[v].get(t)
    if pa is None or pv is None:
        return None
    hy, hp = v2.head_angles(pa, (pv[0], pv[1], pv[2] + zoff - 68.0))
    return (hy + rng.gauss(0, sigma) / max(0.2, math.cos(math.radians(hp))),
            max(-89.0, min(89.0, hp + rng.gauss(0, sigma))))


def main(argv):
    th = theta_from(argv[0])
    pairs = [(argv[i], argv[i + 1]) for i in range(1, len(argv), 2)]
    rng = random.Random(21)
    tr = T.load_demo(*pairs[0])
    S = T.scales_from(tr)
    real_tr, _ = T.build_caches(tr, random.Random(1))
    lr = sorted(T.llr_rec(r, th, S, 0) for r in real_tr[0])
    fas = (0.003, 0.01, 0.02)
    thr = [lr[min(len(lr) - 1, int(len(lr) * (1 - f)))] for f in fas]
    print('train real hitscan hits: %d ; thresholds (LLR) at FA .3/1/2%%: %s' % (len(lr), ' / '.join('%.2f' % x for x in thr)))

    res = defaultdict(lambda: [0, 0, 0, 0])      # scenario -> [n, hit@.3, hit@1, hit@2]
    real_fa = [0, 0, 0, 0]

    def score(d, a, v, t, f):
        rec = T.record(d, a, v, t, f)
        return T.llr_rec(rec, th, S, 0) if rec else None

    def add(name, x):
        if x is None:
            return
        r = res[name]
        r[0] += 1
        for k in range(3):
            r[1 + k] += x > thr[k]

    for p in pairs[1:]:
        d = T.load_demo(*p)
        sh = [s for s in T.shots(d) if s[4] == 0]
        rng.shuffle(sh)
        for (a, v, t, f, cls) in sh[:3000]:
            sd = d.ser[a]
            r0 = L.resid(sd, f)
            pt = d.pos[v].get(t)
            if r0 is None or pt is None or d.pos[a].get(f) is None:
                continue
            x0 = score(d, a, v, t, f)
            if x0 is None:
                continue
            real_fa[0] += 1
            for k in range(3):
                real_fa[1 + k] += x0 > thr[k]
            e, uh, nh, ty, tp, reg, dfb = r0
            hy, hp = v2.head_angles(d.pos[a][f], pt)
            thv = v2.tan(vp.wrap(hy - ty), hp - tp, tp)
            tn = math.hypot(*thv)
            cos_su = (thv[0] * uh[0] + thv[1] * uh[1]) / tn if tn > 1e-6 else 0.0
            moving = reg >= 1

            def run(name, angles):
                """angles: {tick: (yaw, pitch)} overrides; evaluate window; restore."""
                if any(v_ is None for v_ in angles.values()):
                    return
                old = {k: sd[k] for k in angles if k in sd}
                if len(old) != len(angles):
                    return
                for k, val in angles.items():
                    sd[k] = val
                add(name, score(d, a, v, t, f))
                for k, val in old.items():
                    sd[k] = val

            head = lambda s_: point_angle(d, a, v, t, f, 68.0, s_, rng)
            run('perfect head snap (0.3 deg noise)', {f: head(0.3)})
            run('perfect chest snap (0.8 deg noise)', {f: point_angle(d, a, v, t, f, 48.0, 0.8, rng)})
            run('sloppy head snap (1.5 deg noise)', {f: head(1.5)})
            phi = rng.uniform(0, 2 * math.pi)
            for m in (1, 2, 3, 5, 10, 20, 40):
                run('random-direction spike %2d deg' % m, {f: ang_from_tangent(ty, tp, m * math.cos(phi), m * math.sin(phi))})
            if moving and cos_su < -0.3 and 1.0 <= tn < 8.0:
                run('OVERSHOT: head 1-8 deg behind the motion', {f: head(0.3)})
            if moving and cos_su < -0.3 and tn >= 5.0:
                run('OVERSHOT far: head >=5 deg behind the motion', {f: head(0.3)})
            if tn >= 10.0:
                run('head >= 10 deg from trajectory', {f: head(0.3)})
                if reg >= 2:
                    run('head >= 10 deg AND mouse at >= 2 deg/tick', {f: head(0.3)})
            if tn >= 20.0:
                run('head >= 20 deg from trajectory', {f: head(0.3)})
            for k in (2, 3, 4):
                ang = {f + i: head(0.3) for i in range(k)}
                run('STALL: held on head for %d ticks' % k, ang)

    n = max(1, real_fa[0])
    print('\nreal hitscan hits in validation (no injection): n=%d  realised false alarms at FA .3/1/2%% thr: %s' % (
        real_fa[0], ' / '.join('%.2f%%' % (100.0 * real_fa[1 + k] / n) for k in range(3))))
    print('\n%-48s %5s   %s' % ('scenario', 'n', 'detected at FA 0.3% / 1% / 2%'))
    order = [k for k in res if k.startswith('perfect') or k.startswith('sloppy')]
    order += sorted(k for k in res if k.startswith('random'))
    order += [k for k in res if k.startswith('OVER') or k.startswith('head')]
    order += sorted(k for k in res if k.startswith('STALL'))
    for k in order:
        r = res[k]
        print('%-48s %5d   %5.1f%% / %5.1f%% / %5.1f%%' % (k, r[0], 100.0 * r[1] / r[0], 100.0 * r[2] / r[0], 100.0 * r[3] / r[0]))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
