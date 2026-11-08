"""va_silent.py - silent-aim detector from demo view angles: "a single-tick override that
returns to the predicted trajectory".

For a candidate tick c the angle a(c) is compared with two extrapolations:
  fwd : damped-velocity extrapolation from the PAST   (c-6..c-1), what the player was doing
  bwd : the same extrapolation run backwards from the FUTURE (c+1..c+6), where he ends up
S(c) = min(r_fwd, r_bwd) in degrees (great-circle). Legit motion, including flicks, is
explained by at least one side (onset: bwd fits, end: fwd fits). A silent-aim tick is
off both: the angle jumps away for one tick and falls back onto the old path.
S is normalised by the null p95 of the player's speed regime (still / medium / fast / flick),
so a 6 degree miss while tracking counts for far more than 6 degrees mid-flick.

Evaluation without cheater labels:
  * null  : windows with no damage/shot/spawn/teleport nearby  -> thresholds at fixed false-alarm rate
  * damage: window of +-2 ticks around each damage event (legit demos should look like null)
  * power : inject a one-tick snap of size d into real damage ticks, measure detection rate
  * players: per attacker, damage windows above threshold vs expected

    python va_silent.py angles.csv events.csv
"""
import csv
import math
import random
import sys
from collections import defaultdict

import va_predict as vp

G = 0.8            # damped extrapolation factor (fit on held-out demo earlier: K=2, g=0.80)
STEAM64 = 76561197960265728
OFFS = (-2, -1, 0, 1, 2)   # damage tick may sit +-2 ticks from the usercmd that carried the snap
EDGES = (0.5, 2.0, 6.0)    # deg/tick regime edges
RNAME = ('still<0.5', 'medium', 'fast', 'flick>=6')
GUARD = 12                 # ticks to ignore around spawn/teleport


def steam3_to_64(s):
    try:
        return int(s.split(':')[-1].rstrip(']')) + STEAM64
    except ValueError:
        return 0


def load_series(path):
    ser = defaultdict(dict)
    with open(path, newline='', encoding='utf-8') as f:
        for r in csv.DictReader(f):
            try:
                ser[steam3_to_64(r['steam_id'])][int(r['tick'])] = (float(r['viewangle']), float(r['pitchangle']))
            except (ValueError, KeyError):
                pass
    return ser


def load_events(path):
    hurt, fire, reset = defaultdict(list), defaultdict(list), defaultdict(list)
    with open(path, newline='') as f:
        for r in csv.DictReader(f):
            t, a = int(r['tick']), int(r['actor'])
            k = r['kind']
            if k == 'hurt' and a and a != int(r['target']):
                hurt[a].append(t)
            elif k == 'fire' and a:
                fire[a].append(t)
            elif k in ('spawn', 'tele') and a:
                reset[a].append(t)
    return hurt, fire, reset


def extrap(a1, a3):
    """one-step damped extrapolation beyond a1 using the 2-tick velocity (a1-a3)/2."""
    vy = vp.wrap(a1[0] - a3[0]) / 2.0
    vpi = (a1[1] - a3[1]) / 2.0
    return a1[0] + G * vy, max(-89.0, min(89.0, a1[1] + G * vpi))


def regime(v):
    return 0 if v < EDGES[0] else (1 if v < EDGES[1] else (2 if v < EDGES[2] else 3))


def S(sd, c, inject=None, override=None):
    """-> (score_deg, regime) or None. override=(yaw, pitch) replaces a(c) outright."""
    cur = sd.get(c)
    if cur is None:
        return None
    pre, post = [], []
    for k in (1, 2, 3):
        a, b = sd.get(c - k), sd.get(c + k)
        if a is None or b is None:
            return None
        pre.append(a)
        post.append(b)
    ay, ap = override if override else cur
    if inject:
        ay, ap = ay + inject[0], max(-89.0, min(89.0, ap + inject[1]))
    fy, fp = extrap(pre[0], pre[2])
    by, bp = extrap(post[0], post[2])
    rf = vp.gc_err(ay, ap, fy, fp)
    rb = vp.gc_err(ay, ap, by, bp)
    vpre = vp.gc_err(pre[0][0], pre[0][1], pre[2][0], pre[2][1]) / 2.0
    vpost = vp.gc_err(post[0][0], post[0][1], post[2][0], post[2][1]) / 2.0
    return min(rf, rb), regime(max(vpre, vpost))


def Sw(sd, t, T, inject_at=None, inject=None):
    """Window score around event tick t: max over offsets of S / T[regime]. -> (score, regime_at_max)"""
    best = None
    for o in OFFS:
        c = t + o
        r = S(sd, c, inject if (inject_at is not None and c == inject_at) else None)
        if r is None:
            continue
        n = r[0] / T[r[1]]
        if best is None or n > best[0]:
            best = (n, r[1])
    return best


def q(v, p):
    v = sorted(v)
    return v[min(len(v) - 1, int(len(v) * p))] if v else float('nan')


def main(argv):
    ser = load_series(argv[0])
    hurt, fire, reset = load_events(argv[1])
    random.seed(7)
    print('players=%d  hurt=%d  fire=%d  spawn/tele=%d' % (
        len(ser), sum(map(len, hurt.values())), sum(map(len, fire.values())), sum(map(len, reset.values()))))
    near_ev = defaultdict(set)      # ticks too close to a damage / shot event
    near_rs = defaultdict(set)      # ticks too close to a spawn / teleport
    for a, ts in list(hurt.items()) + list(fire.items()):
        for t in ts:
            near_ev[a].update(range(t - 8, t + 9))
    for a, ts in reset.items():
        for t in ts:
            near_rs[a].update(range(t - GUARD, t + GUARD + 1))

    # stage 1: per-regime scale = null p95 of S over quiet ticks
    byreg = defaultdict(list)
    quiet = []
    for sid, sd in ser.items():
        for t in sorted(sd)[::3]:
            if t in near_ev[sid] or t in near_rs[sid]:
                continue
            r = S(sd, t)
            if r:
                byreg[r[1]].append(r[0])
                quiet.append((sid, t))
    T = {}
    print('\nquiet ticks per speed regime (deg/tick), S = min(fwd,bwd) residual in deg:')
    for r in range(4):
        v = byreg[r]
        T[r] = max(0.3, q(v, 0.95))
        print('  %-10s n=%6d  p50=%.2f  p95=%.2f  p99=%.2f' % (RNAME[r], len(v), q(v, .5), q(v, .95), q(v, .99)))

    # stage 2: window null on normalised score
    nullw = []
    for sid, t in quiet[::2]:
        r = Sw(ser[sid], t, T)
        if r:
            nullw.append(r[0])
    thr = {fpr: q(nullw, 1 - fpr) for fpr in (0.01, 0.001)}
    print('\nnull windows n=%d, normalised score thresholds: FPR 1%% -> %.2f   FPR 0.1%% -> %.2f' % (
        len(nullw), thr[0.01], thr[0.001]))

    dmg, per = [], {}
    for a, ts in hurt.items():
        sd = ser.get(a)
        if not sd:
            continue
        ex = [0, 0, 0]
        for t in ts:
            if any((t + o) in near_rs[a] for o in (0,)):
                continue
            r = Sw(sd, t, T)
            if r is None:
                continue
            dmg.append(r[0])
            ex[0] += 1
            ex[1] += r[0] > thr[0.01]
            ex[2] += r[0] > thr[0.001]
        per[a] = ex
    n = max(1, len(dmg))
    print('damage windows: n=%d  > FPR1%% thr: %.2f%%   > FPR0.1%% thr: %.2f%%   (null: 1.00%% / 0.10%%)' % (
        len(dmg), 100.0 * sum(1 for s in dmg if s > thr[0.01]) / n, 100.0 * sum(1 for s in dmg if s > thr[0.001]) / n))

    pairs = [(a, t) for a, ts in hurt.items() if a in ser for t in ts if t not in near_rs[a]]
    random.shuffle(pairs)
    pairs = pairs[:2000]
    print('\npower: injected one-tick snap (random direction) at the damage tick, by speed regime at that tick')
    print('  snap  | detect@FPR1%%  by regime %s | all' % ' / '.join(RNAME))
    for d in (1, 2, 3, 5, 8, 12, 20, 40):
        hit = defaultdict(lambda: [0, 0])
        for a, t in pairs:
            ang = random.uniform(0, 2 * math.pi)
            r = Sw(ser[a], t, T, t, (d * math.cos(ang), d * math.sin(ang)))
            if r is None:
                continue
            hit[r[1]][0] += 1
            hit[r[1]][1] += r[0] > thr[0.01]
            hit[-1][0] += 1
            hit[-1][1] += r[0] > thr[0.01]
        cells = ['%3.0f%%(n%d)' % (100.0 * hit[r][1] / max(1, hit[r][0]), hit[r][0]) for r in range(4)]
        print('  %4d  | %s | %3.0f%%' % (d, ' / '.join(cells), 100.0 * hit[-1][1] / max(1, hit[-1][0])))

    print('\nper attacker (windows above thresholds; null expects 1%% and 0.1%%):')
    for a, (n_, e1, e2) in sorted(per.items(), key=lambda kv: -(kv[1][1] / max(1, kv[1][0])))[:8]:
        print('  %d  hurt=%4d  >1%%thr: %3d (%.1f%%)   >0.1%%thr: %3d (%.1f%%)' % (
            a, n_, e1, 100.0 * e1 / max(1, n_), e2, 100.0 * e2 / max(1, n_)))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
