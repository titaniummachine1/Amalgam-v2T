"""va_silent2.py - silent-aim evidence = spike + "snapped onto the victim's head" + direction.

Per damage event (attacker a, victim v) we look at the tick c (within +-2) where the angle is
furthest from the local trajectory (two-sided extrapolation, see va_silent) and compute:
  A      spike size, normalised by the player's speed regime        (va_silent)
  d_act  angular distance from the ACTUAL angle at c to the victim's head point
  |t|    distance from the TRAJECTORY to the head (how far the aimbot had to move)
  kappa  how much of that distance the override covered (1 = jumped exactly onto the head)
  cdir   cosine between the override vector and the motion direction in the (yaw, pitch) plane
         (-1 = the angle jumped backwards against the mouse movement)
A legit crosshair noise has no reason to land on the head; a silent aimbot does, so the head
condition lets us accept a much smaller spike A at the same false-alarm rate, i.e. the cheater
needs a smaller aimbot FOV to stay hidden. Power is measured with simulated head snaps injected
at quiet ticks (victim = nearest other player); false alarms are measured on the real damage events.

    python va_silent2.py angles.csv events.csv
"""
import csv
import math
import random
import sys
from collections import defaultdict

import va_predict as vp
import va_silent as vs

EYE = 68.0          # eye height; head point ~ victim origin + EYE (error < 0.4 deg at 800 hu)
HEAD_R = 1.5        # deg: "hit the head" radius for the gate
HEAD_SIGMA = 0.4    # deg: simulated aimbot hit-point noise


def load_pos(path):
    pos = defaultdict(dict)
    with open(path, newline='', encoding='utf-8') as f:
        for r in csv.DictReader(f):
            try:
                pos[vs.steam3_to_64(r['steam_id'])][int(r['tick'])] = (
                    float(r['origin_x']), float(r['origin_y']), float(r['origin_z']))
            except (ValueError, KeyError):
                pass
    return pos


def load_hurt(path):
    out = []
    with open(path, newline='') as f:
        for r in csv.DictReader(f):
            if r['kind'] == 'hurt':
                a, v = int(r['actor']), int(r['target'])
                if a and v and a != v:
                    out.append((int(r['tick']), a, v))
    return out


def tan(dy, dp, pitch):
    return dy * math.cos(math.radians(pitch)), dp


def head_angles(pa, pv):
    dx, dy = pv[0] - pa[0], pv[1] - pa[1]
    dz = pv[2] - pa[2]                      # eye heights cancel
    return math.degrees(math.atan2(dy, dx)), math.degrees(math.atan2(-dz, max(1.0, math.hypot(dx, dy))))


def evidence(ser, pos, a, v, c, T, override=None):
    sd = ser[a]
    r = vs.S(sd, c, override=override)
    if r is None or c not in pos[a] or c not in pos[v]:
        return None
    sc, reg = r
    cur = override if override else sd[c]
    pre1, pre3, post1, post3 = sd[c - 1], sd[c - 3], sd[c + 1], sd[c + 3]
    fy, fp = vs.extrap(pre1, pre3)
    by, bp = vs.extrap(post1, post3)
    ty = fy + vp.wrap(by - fy) / 2.0
    tp = (fp + bp) / 2.0
    e = tan(vp.wrap(cur[0] - ty), cur[1] - tp, tp)
    hy, hp = head_angles(pos[a][c], pos[v][c])
    t = tan(vp.wrap(hy - ty), hp - tp, tp)
    u = tan(vp.wrap(post1[0] - pre1[0]) / 2.0, (post1[1] - pre1[1]) / 2.0, tp)
    emag, tn, un = math.hypot(*e), math.hypot(*t), math.hypot(*u)
    d_act = math.hypot(e[0] - t[0], e[1] - t[1])
    kappa = (e[0] * t[0] + e[1] * t[1]) / (tn * tn) if tn > 1e-6 else 0.0
    cdir = (e[0] * u[0] + e[1] * u[1]) / (emag * un) if emag > 1e-6 and un > 0.05 else None
    return {'A': sc / T[reg], 'reg': reg, 'd_act': d_act, 'tn': tn, 'kappa': kappa,
            'cdir': cdir, 'emag': emag, 'hyp': (hy, hp)}


def best_window(ser, pos, a, v, t, T):
    best = None
    for o in vs.OFFS:
        ev = evidence(ser, pos, a, v, t + o, T)
        if ev and (best is None or ev['A'] > best['A']):
            best = ev
    return best


def tests(ev, athr):
    """-> tuple of booleans for the three detectors."""
    spike = ev['A'] > athr
    head = ev['d_act'] <= HEAD_R and 0.5 <= ev['kappa'] <= 1.5
    back = ev['cdir'] is not None and ev['cdir'] < 0.0
    return (spike, spike and head, spike and head and back)


def main(argv):
    ser = vs.load_series(argv[0])
    pos = load_pos(argv[0])
    hurt_ev = load_hurt(argv[1])
    _, fire, reset = vs.load_events(argv[1])
    random.seed(11)

    near_rs = defaultdict(set)
    for a, ts in reset.items():
        for t in ts:
            near_rs[a].update(range(t - vs.GUARD, t + vs.GUARD + 1))
    near_ev = defaultdict(set)
    for (t, a, v) in hurt_ev:
        near_ev[a].update(range(t - 8, t + 9))
    for a, ts in fire.items():
        for t in ts:
            near_ev[a].update(range(t - 8, t + 9))

    # scale per speed regime (null p95), as in va_silent
    byreg = defaultdict(list)
    quiet = []
    for sid, sd in ser.items():
        for t in sorted(sd)[::3]:
            if t in near_ev[sid] or t in near_rs[sid]:
                continue
            r = vs.S(sd, t)
            if r:
                byreg[r[1]].append(r[0])
                quiet.append((sid, t))
    T = {r: max(0.3, vs.q(byreg[r], 0.95)) for r in range(4)}

    # legit: real damage events
    legit = []
    for (t, a, v) in hurt_ev:
        if a not in ser or v not in ser or t in near_rs[a]:
            continue
        ev = best_window(ser, pos, a, v, t, T)
        if ev:
            legit.append(ev)
    ds = sorted(e['d_act'] for e in legit)
    print('legit damage events with both players visible: %d' % len(legit))
    print('  crosshair->head distance at damage (deg): p10=%.1f p50=%.1f p90=%.1f ; within %.1f deg of head: %.1f%%' % (
        vs.q(ds, .1), vs.q(ds, .5), vs.q(ds, .9), HEAD_R, 100.0 * sum(1 for d in ds if d <= HEAD_R) / len(ds)))
    cd = [e['cdir'] for e in legit if e['A'] > 1.5 and e['cdir'] is not None]
    if cd:
        print('  legit spikes (A>1.5): n=%d, cos(override, motion): mean=%.2f, share going backwards (<0)=%.0f%%' % (
            len(cd), sum(cd) / len(cd), 100.0 * sum(1 for x in cd if x < 0) / len(cd)))

    # simulated head snaps at quiet ticks, victim = nearest other player within 2500 hu
    random.shuffle(quiet)
    inj = []
    for sid, t in quiet:
        if len(inj) >= 6000:
            break
        pa = pos[sid].get(t)
        if pa is None:
            continue
        best, bd = None, 1e18
        for o in ser:
            if o == sid or t not in pos[o]:
                continue
            q_ = pos[o][t]
            d = (q_[0] - pa[0]) ** 2 + (q_[1] - pa[1]) ** 2
            if d < bd:
                best, bd = o, d
        if best is None or bd > 2500.0 ** 2:
            continue
        hy, hp = head_angles(pa, pos[best][t])
        ang = (hy + random.gauss(0, HEAD_SIGMA) / max(0.2, math.cos(math.radians(hp))),
               max(-89.0, min(89.0, hp + random.gauss(0, HEAD_SIGMA))))
        ev = evidence(ser, pos, sid, best, t, T, override=ang)
        if ev:
            inj.append(ev)
    print('simulated head snaps: %d (hit-point noise %.1f deg)' % (len(inj), HEAD_SIGMA))

    buckets = ((0, 1), (1, 2), (2, 4), (4, 8), (8, 16), (16, 400))
    names = ('spike only', 'spike + head', 'spike + head + backwards')
    print('\nfalse-alarm rate on real damage events | detection of a head snap by snap size (deg)')
    print('A thr | detector                    | legit FA |  ' + '  '.join('%d-%d' % b for b in buckets))
    for athr in (1.0, 2.0, 3.0, 5.0):
        for k, nm in enumerate(names):
            fa = sum(1 for e in legit if tests(e, athr)[k]) / len(legit)
            cells = []
            for lo, hi in buckets:
                sub = [e for e in inj if lo <= e['tn'] < hi]
                cells.append('%4.0f%%' % (100.0 * sum(1 for e in sub if tests(e, athr)[k]) / len(sub)) if len(sub) >= 20 else '  n/a')
            print('%4.1f  | %-27s | %6.2f%% | %s' % (athr, nm, 100.0 * fa, '  '.join(cells)))
    print('(bucket sizes: %s)' % ', '.join('%d-%d:%d' % (lo, hi, sum(1 for e in inj if lo <= e['tn'] < hi)) for lo, hi in buckets))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
