"""va_inertia.py - personal aim inertia: how hard does THIS player's hand accelerate at each mouse speed?

A one-tick "side quest" onto a hitbox and back needs two huge, opposite accelerations in a row. How unnatural that is
depends on the player: a smooth low-sensitivity player never accelerates like that, a jittery high-sensitivity player
sometimes almost does. So we estimate, per player, the robust scale of his angular acceleration (second difference of
the view angle, tangent plane) on ordinary ticks (no shot within 8 ticks, no spawn/teleport), per speed regime, and
express it relative to the population. The legit-noise scale of the detector is then multiplied by ratio**GAMMA.

  ratio_p = median over regimes (with >= MIN_N samples) of  median|acc|_p,reg / median|acc|_population,reg
"""
import math
from collections import defaultdict

import va_predict as vp
import va_silent as vs
import va_silent2 as v2

MIN_N = 200
CLAMP = (0.4, 3.0)


COMBAT = False          # True: inertia from ticks around damage the player dealt (va_tune.combat_ticks)


def accel_samples(d):
    """-> {player: {regime: [|acc|]}} on ordinary (or combat, if COMBAT) ticks of demo d (va_tune.Demo)."""
    import va_tune as T
    out = defaultdict(lambda: defaultdict(list))
    dmg_by = T.hitscan_damage_ticks(d) if COMBAT else None
    for a, sd in d.ser.items():
        near = d.near_ev.get(a, set())
        guard = d.near_rs.get(a, set())
        ticks = T.combat_ticks(d, a, dmg_by) if COMBAT else sorted(sd)[::2]
        for t in ticks:
            if not COMBAT and (t in near or t in guard):
                continue
            p0, p1, p2 = sd.get(t - 1), sd.get(t), sd.get(t + 1)
            if p0 is None or p2 is None:
                continue
            acc = math.hypot(*v2.tan(vp.wrap(p2[0] - 2 * p1[0] + p0[0]) if abs(vp.wrap(p2[0] - p0[0])) < 90 else 0.0,
                                     p2[1] - 2 * p1[1] + p0[1], p1[1]))
            v = vp.gc_err(p0[0], p0[1], p2[0], p2[1]) / 2.0
            out[a][vs.regime(v)].append(acc)
    return out


def population(demos):
    pool = defaultdict(list)
    for d in demos:
        for a, by in accel_samples(d).items():
            for r, v in by.items():
                pool[r] += v
    return {r: sorted(v)[len(v) // 2] for r, v in pool.items() if v}


def ratios(d, pop):
    res = {}
    for a, by in accel_samples(d).items():
        rs = []
        for r, v in by.items():
            if len(v) >= MIN_N and pop.get(r, 0) > 1e-6:
                v = sorted(v)
                med = v[len(v) // 2]
                if med > 1e-6:
                    rs.append(med / pop[r])
        if rs:
            rs.sort()
            res[a] = min(CLAMP[1], max(CLAMP[0], rs[len(rs) // 2]))
    return res
