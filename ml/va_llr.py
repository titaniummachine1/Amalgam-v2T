"""va_llr.py - ONE stacked silent-aim statistic: log-likelihood ratio per damage event.

counterfactual : tr = local extrapolation of the view angle (past AND future, no override)
observed       : a(c) at the damage tick (best of +-2 ticks)
residual       : e = a(c) - tr, in the (yaw*cos(pitch), pitch) tangent plane, split along / across
                 the mouse motion direction (e_par, e_perp)

H0 (legit aim) : e_par, e_perp ~ independent heavy-tailed Student-t, scale fitted per speed regime
                 on ordinary ticks + shots that missed.
H1 (silent aim): the angle was overridden onto a hit point: e = (hit point - tr) + N(0, s^2),
                 hit point = head (s=0.4 deg) or body (s=1.5 deg), 50/50.
LLR = log p1(e) - log p0(e).  Large when the override is big for this speed, off the motion line
(backwards / sideways), AND lands on the head; ~0 when the trajectory was already on target
(nothing to hide), negative when the residual is ordinary.
Per player the event LLRs are stacked via a binomial test on how many exceed the event threshold.

    python va_llr.py angles.csv events.csv
"""
import math
import random
import sys
from collections import defaultdict

import va_predict as vp
import va_silent as vs
import va_silent2 as v2

import va_traj

NU = 2.5


def _arg(name, default):
    for a in sys.argv:
        if a.startswith('--%s=' % name):
            return a.split('=', 1)[1]
    return default


TRAJ = _arg('traj', 'poly2_3')       # trajectory model: damped | poly<order>_<half> | acc_<half>_<lambda> (smoothing spline)
TWARP = float(_arg('twarp', '0'))    # closest point on the spline within +-TWARP ticks (0 = exactly at the shot tick)
AMB = _arg('amb', 'dfb')             # trust measure: dfb (past/future disagreement) | rough | both | none
USE_FB = AMB != 'none'
# Explicit "snapped straight back" term. OFF by default: measured 2026-11-08 it LOWERED power
# (1-2 deg snaps 89% -> 80% at FA 1%), because the return is already encoded by the two-sided
# interpolation (fit excludes c, passes through c+1..c+3) plus the past/future agreement factor;
# adding it again double counts and penalises snaps that land along the player's own motion.
RET = _arg('ret', 'off') == 'on'
RP = {}                              # per regime: (beta, s0, s1, othr), fitted in main


def past_pred(sd, c):
    """Past-only damped prediction of the angle at c and c+1 (what he was doing before the shot)."""
    a1, a3 = sd.get(c - 1), sd.get(c - 3)
    if a1 is None or a3 is None:
        return None
    vy, vpi = vp.wrap(a1[0] - a3[0]) / 2.0, (a1[1] - a3[1]) / 2.0
    k1, k2 = vs.G, vs.G + vs.G * vs.G
    return (a1[0] + k1 * vy, a1[1] + k1 * vpi), (a1[0] + k2 * vy, a1[1] + k2 * vpi)


def ret_vec(sd, c):
    """o = how far a(c) left the old trajectory, r = where a(c+1) is relative to the OLD trajectory."""
    pp = pp_ = past_pred(sd, c)
    a0, an = sd.get(c), sd.get(c + 1)
    if pp is None or a0 is None or an is None:
        return None
    p1, p2 = pp_
    o = v2.tan(vp.wrap(a0[0] - p1[0]), a0[1] - p1[1], p1[1])
    r = v2.tan(vp.wrap(an[0] - p2[0]), an[1] - p2[1], p1[1])
    return o, r


def ret_llr(sd, c, reg):
    """log p(r | o, silent) - log p(r | o, legit). Silent: r is ordinary extrapolation error (the snap
    did not move his real aim). Legit: the aim really went to a(c), so r ~ beta*o."""
    rv = ret_vec(sd, c)
    if rv is None or reg not in RP:
        return 0.0
    o, r = rv
    beta, s0, s1, othr = RP[reg]
    if math.hypot(*o) < othr:
        return 0.0
    l_sil = logt(r[0], s1) + logt(r[1], s1)
    l_leg = logt(r[0] - beta * o[0], s0) + logt(r[1] - beta * o[1], s0)
    return l_sil - l_leg
S_HEAD, S_BODY = 0.4, 1.5
BODY_DZ = 20.0       # body point sits this far below the head point (eye 68 -> chest ~48)


def logt(x, s):
    return (math.lgamma((NU + 1) / 2) - math.lgamma(NU / 2) - 0.5 * math.log(NU * math.pi) - math.log(s)
            - (NU + 1) / 2 * math.log(1 + (x / s) ** 2 / NU))


def lognorm2(dx, dy, s):
    return -math.log(2 * math.pi * s * s) - (dx * dx + dy * dy) / (2 * s * s)


def resid(sd, c):
    """-> (e, uhat, nhat, tr_pitch, regime) or None; e in tangent plane degrees."""
    r = vs.S(sd, c)
    if r is None:
        return None
    pre1, pre3, post1, post3 = sd[c - 1], sd[c - 3], sd[c + 1], sd[c + 3]
    fy, fp = vs.extrap(pre1, pre3)
    by, bp = vs.extrap(post1, post3)
    ty = fy + vp.wrap(by - fy) / 2.0
    tp = (fp + bp) / 2.0
    if TRAJ != 'damped':
        pt = va_traj.estimator(TRAJ)(sd, c)
        if pt is None:
            return None
        ty, tp = pt
    cur = sd[c]
    if TWARP and TRAJ.count('_') == 2:
        # closest point of the smoothing-spline path within +-TWARP ticks of the shot tick (sub-tick timing jitter)
        kind, h, lam = TRAJ.split('_')
        ks = list(range(-int(TWARP * 4), int(TWARP * 4) + 1))
        path = va_traj.smooth_path(sd, c, 2 if kind == 'acc' else 3, int(h), float(lam), ks)
        if path:
            best_d = None
            for py_, pp_ in path:
                dd = vp.gc_err(cur[0], cur[1], py_, pp_)
                if best_d is None or dd < best_d:
                    best_d, ty, tp = dd, py_, pp_
    e = v2.tan(vp.wrap(cur[0] - ty), cur[1] - tp, tp)
    u = v2.tan(vp.wrap(post1[0] - pre1[0]) / 2.0, (post1[1] - pre1[1]) / 2.0, tp)
    un = math.hypot(*u)
    if un > 0.05:
        uh = (u[0] / un, u[1] / un)
    else:
        uh = (1.0, 0.0)
    nh = (-uh[1], uh[0])
    # how much the past-based and future-based extrapolations disagree at c: if they do, the
    # "original trajectory" is ambiguous (real direction change) and a residual means less
    dfb = math.hypot(*v2.tan(vp.wrap(by - fy), bp - fp, tp)) if AMB in ('dfb', 'both') else 0.0
    if AMB in ('rough', 'both'):
        def d2(a, b, cc):       # second difference of three consecutive angles (tangent plane)
            return v2.tan(vp.wrap(a[0] - 2 * b[0] + cc[0]) if abs(a[0] - b[0]) < 180 else 0.0, a[1] - 2 * b[1] + cc[1], tp)
        rl = math.hypot(*d2(sd[c - 1], sd[c - 2], sd[c - 3]))
        rr = math.hypot(*d2(sd[c + 1], sd[c + 2], sd[c + 3]))
        dfb = math.hypot(dfb, 0.5 * (rl + rr)) if AMB == 'both' else 0.5 * (rl + rr)
    return e, uh, nh, ty, tp, r[1], dfb


def fit_scales(ser, near_ev, near_rs, fire, hurt_by):
    """Per-regime scales of (e_par, e_perp) from quiet ticks and missed shots."""
    acc = defaultdict(lambda: ([], []))
    for sid, sd in ser.items():
        cand = [t for t in sorted(sd)[::3] if t not in near_ev[sid] and t not in near_rs[sid]]
        ms = [t for t in fire.get(sid, []) if not any((t + o) in hurt_by[sid] for o in range(-4, 5))
              and t not in near_rs[sid]]
        for t in cand + ms:
            r = resid(sd, t)
            if r:
                e, uh, nh, _, _, reg, dfb = r
                if dfb > 0.5:           # fit scales on clean-trajectory ticks; dfb widens them in use
                    continue
                acc[reg][0].append(abs(e[0] * uh[0] + e[1] * uh[1]))
                acc[reg][1].append(abs(e[0] * nh[0] + e[1] * nh[1]))
    P = {}
    for reg in range(4):
        a, b = sorted(acc[reg][0]), sorted(acc[reg][1])
        P[reg] = (max(0.03, a[len(a) // 2] / 0.75), max(0.03, b[len(b) // 2] / 0.75), len(a))
    return P


def llr_tick(ser, pos, a, v, c, P):
    sd = ser[a]
    r = resid(sd, c)
    if r is None or c not in pos[a] or c not in pos[v]:
        return None
    e, uh, nh, ty, tp, reg, dfb = r
    sp, sn, _ = P[reg]
    if USE_FB:      # trajectory uncertainty adds in quadrature to the legit-noise scale
        sp, sn = math.hypot(sp, 0.5 * dfb), math.hypot(sn, 0.5 * dfb)
    l0 = logt(e[0] * uh[0] + e[1] * uh[1], sp) + logt(e[0] * nh[0] + e[1] * nh[1], sn)
    hy, hp = v2.head_angles(pos[a][c], pos[v][c])
    th = v2.tan(vp.wrap(hy - ty), hp - tp, tp)
    # body point: same direction, 20 hu lower -> convert to angle shift at the victim's distance
    dx, dy = pos[v][c][0] - pos[a][c][0], pos[v][c][1] - pos[a][c][1]
    dist = max(1.0, math.hypot(dx, dy))
    tb = (th[0], th[1] + math.degrees(math.atan2(BODY_DZ, dist)))
    l1a = lognorm2(e[0] - th[0], e[1] - th[1], S_HEAD)
    l1b = lognorm2(e[0] - tb[0], e[1] - tb[1], S_BODY)
    m = max(l1a, l1b)
    l1 = m + math.log(0.5 * math.exp(l1a - m) + 0.5 * math.exp(l1b - m))
    return (l1 - l0) + (ret_llr(sd, c, reg) if RET else 0.0)


def llr_event(ser, pos, a, v, t, P):
    best = None
    for o in vs.OFFS:
        x = llr_tick(ser, pos, a, v, t + o, P)
        if x is not None and (best is None or x > best):
            best = x
    return best


def inject_head(ser, pos, a, v, t, rng):
    """Override a(t) onto the head (noise S_HEAD). Returns (undo_value) after mutating ser."""
    pa, pv = pos[a].get(t), pos[v].get(t)
    if pa is None or pv is None or t not in ser[a]:
        return None
    hy, hp = v2.head_angles(pa, pv)
    old = ser[a][t]
    ser[a][t] = (hy + rng.gauss(0, S_HEAD) / max(0.2, math.cos(math.radians(hp))),
                 max(-89.0, min(89.0, hp + rng.gauss(0, S_HEAD))))
    return old


def binom_tail(k, n, p):
    if k <= 0:
        return 1.0
    p = min(max(p, 1e-12), 1 - 1e-12)
    tot = 0.0
    for i in range(k, n + 1):
        tot += math.exp(math.lgamma(n + 1) - math.lgamma(i + 1) - math.lgamma(n - i + 1)
                        + i * math.log(p) + (n - i) * math.log(1 - p))
    return min(1.0, tot)


def main(argv):
    ser = vs.load_series(argv[0])
    pos = v2.load_pos(argv[0])
    hurt = v2.load_hurt(argv[1])
    _, fire, reset = vs.load_events(argv[1])
    rng = random.Random(5)

    near_rs = defaultdict(set)
    for a, ts in reset.items():
        for t in ts:
            near_rs[a].update(range(t - vs.GUARD, t + vs.GUARD + 1))
    near_ev = defaultdict(set)
    hurt_by = defaultdict(set)
    for (t, a, v) in hurt:
        near_ev[a].update(range(t - 8, t + 9))
        hurt_by[a].add(t)
    for a, ts in fire.items():
        for t in ts:
            near_ev[a].update(range(t - 8, t + 9))

    P = fit_scales(ser, near_ev, near_rs, fire, hurt_by)
    print('H0 scales (deg) per speed regime  [along-motion, across-motion, n]:')
    for reg in range(4):
        print('  %-10s %.3f  %.3f  n=%d' % (vs.RNAME[reg], P[reg][0], P[reg][1], P[reg][2]))

    # return model: on quiet ticks, how does the next tick relate to a deviation at c?
    acc = defaultdict(list)
    for sid, sd in ser.items():
        for t in sorted(sd)[::3]:
            if t in near_ev[sid] or t in near_rs[sid]:
                continue
            r = vs.S(sd, t)
            rv = ret_vec(sd, t)
            if r and rv:
                acc[r[1]].append(rv)
    print('\nreturn model per regime (quiet ticks): next-tick offset r ~ beta * deviation o when legit')
    for reg in range(4):
        rows = acc[reg]
        comps = sorted(abs(x) for o, r in rows for x in r)
        s1 = max(0.03, comps[len(comps) // 2] / 0.75)
        othr = max(0.3, 2.0 * P[reg][0])
        big = [(o, r) for o, r in rows if math.hypot(*o) >= othr]
        if len(big) >= 50:
            beta = sum(o[0] * r[0] + o[1] * r[1] for o, r in big) / sum(o[0] ** 2 + o[1] ** 2 for o, r in big)
            res_ = sorted(abs(x) for o, r in big for x in (r[0] - beta * o[0], r[1] - beta * o[1]))
            s0 = max(0.03, res_[len(res_) // 2] / 0.75)
        else:
            beta, s0 = 1.0, s1
        RP[reg] = (beta, s0, s1, othr)
        print('  %-10s n_big=%6d  beta=%.2f  s_legit=%.2f  s_silent=%.2f  (deviation >= %.2f deg)' % (
            vs.RNAME[reg], len(big), beta, s0, s1, othr))
    if not RET:
        print('  (return term OFF for this run)')

    # real damage events -> legit reference
    ev = []   # (a, v, t, llr, |t_head|)
    for (t, a, v) in hurt:
        if a not in ser or v not in ser or t in near_rs[a]:
            continue
        x = llr_event(ser, pos, a, v, t, P)
        if x is not None:
            ev.append((a, v, t, x))
    L = sorted(x for *_, x in ev)
    n = len(L)
    print('\nreal damage events: %d   LLR percentiles: p50=%.1f p90=%.1f p99=%.1f p99.9=%.1f max=%.1f' % (
        n, vs.q(L, .5), vs.q(L, .9), vs.q(L, .99), vs.q(L, .999), L[-1]))
    thr = {fa: vs.q(L, 1 - fa) for fa in (0.01, 0.003)}
    print('event thresholds: FA 1%% -> LLR %.1f   FA 0.3%% -> LLR %.1f' % (thr[0.01], thr[0.003]))

    # direction diagnostics: is "against the motion" informative, or is legit residual sign symmetric?
    neg = tot = 0
    for sid, sd in ser.items():
        for t in sorted(sd)[::3]:
            if t in near_ev[sid] or t in near_rs[sid]:
                continue
            r = resid(sd, t)
            if r and r[5] >= 1 and r[6] < 0.5:
                par = r[0][0] * r[1][0] + r[0][1] * r[1][1]
                if abs(par) > 2 * P[r[5]][0]:
                    tot += 1
                    neg += par < 0
    print('\nlegit along-motion residuals larger than 2 scales (moving ticks): %d, going BACKWARDS: %.1f%%' % (
        tot, 100.0 * neg / max(1, tot)))

    def cos_hist(rows):
        h = [0] * 4
        for c in rows:
            h[0 if c < -0.5 else (1 if c < 0 else (2 if c < 0.5 else 3))] += 1
        n_ = max(1, sum(h))
        return ' / '.join('%2.0f%%' % (100.0 * x / n_) for x in h), sum(h)

    # power: head snap injected at real damage events (the cheater uses the snap on that hit)
    print('\npower of the stacked LLR when a real hit is replaced by a head snap, by how far the')
    print('trajectory was from the head (= aimbot FOV needed for that hit):')
    sizes = ((0, 1), (1, 2), (2, 4), (4, 8), (8, 16), (16, 400))
    res = defaultdict(lambda: [0, 0, 0])
    legit_cos, snap_cos = [], []
    llr_real = {(a, v, t): x for a, v, t, x in ev}
    classes = defaultdict(lambda: [0, 0, 0])
    pairs = [(a, v, t) for a, v, t, _ in ev]
    rng.shuffle(pairs)
    for a, v, t in pairs[:1500]:
        r0 = resid(ser[a], t)
        if r0 is None or t not in pos[a] or t not in pos[v]:
            continue
        hy, hp = v2.head_angles(pos[a][t], pos[v][t])
        tn = math.hypot(*v2.tan(vp.wrap(hy - r0[3]), hp - r0[4], r0[4]))
        em = math.hypot(*r0[0])
        if em > 1.0:
            legit_cos.append(r0[0][0] * r0[1][0] / em + r0[0][1] * r0[1][1] / em)
        old = inject_head(ser, pos, a, v, t, rng)
        if old is None:
            continue
        r1 = resid(ser[a], t)
        if r1 and math.hypot(*r1[0]) > 1.0:
            snap_cos.append((r1[0][0] * r1[1][0] + r1[0][1] * r1[1][1]) / math.hypot(*r1[0]))
        x = llr_event(ser, pos, a, v, t, P)
        ser[a][t] = old
        if x is None:
            continue
        for k, (lo, hi) in enumerate(sizes):
            if lo <= tn < hi:
                res[k][0] += 1
                res[k][1] += x > thr[0.01]
                res[k][2] += x > thr[0.003]
        # situation classes: where was the head relative to the mouse motion, did he really U-turn?
        sdd = ser[a]
        th = v2.tan(vp.wrap(hy - r0[3]), hp - r0[4], r0[4])
        cos_su = (th[0] * r0[1][0] + th[1] * r0[1][1]) / tn if tn > 1e-6 else 0.0
        moving = r0[5] >= 1
        pre = v2.tan(vp.wrap(sdd[t - 1][0] - sdd[t - 3][0]), sdd[t - 1][1] - sdd[t - 3][1], r0[4])
        post = v2.tan(vp.wrap(sdd[t + 3][0] - sdd[t + 1][0]), sdd[t + 3][1] - sdd[t + 1][1], r0[4])
        npre, npost = math.hypot(*pre), math.hypot(*post)
        uturn = npre > 0.6 and npost > 0.6 and (pre[0] * post[0] + pre[1] * post[1]) < 0
        cls = ['all hits']
        if moving:
            cls.append('mouse moving (>=0.5 deg/tick)')
            if cos_su < -0.3 and 1.0 <= tn < 8.0:
                cls.append('overshot: head BEHIND the motion, 1-8 deg')
            if cos_su > 0.3 and 1.0 <= tn < 8.0:
                cls.append('head AHEAD of the motion, 1-8 deg')
        if uturn:
            cls.append('REAL U-TURN: motion reverses around the hit')
        x0 = llr_real.get((a, v, t))
        for c_ in cls:
            sc = classes[c_]
            sc[0] += 1
            sc[1] += (x0 is not None and x0 > thr[0.01])
            sc[2] += x > thr[0.01]
    print('  snap size (deg) | detect @FA1%% | detect @FA0.3%%')
    for k, (lo, hi) in enumerate(sizes):
        c = res[k]
        if c[0]:
            print('  %3d - %-3d (n=%3d) |   %5.1f%%    |   %5.1f%%' % (lo, hi, c[0], 100.0 * c[1] / c[0], 100.0 * c[2] / c[0]))

    print('\nsituation classes (threshold = FA 1%% overall): does a REAL human U-turn / overshoot-correction')
    print('look like a snap-back? legit false alarms vs detection of an injected head snap, same hits:')
    print('  %-48s %5s  %9s  %9s' % ('class', 'n', 'legit FA', 'snap det'))
    for c_ in ('all hits', 'mouse moving (>=0.5 deg/tick)', 'overshot: head BEHIND the motion, 1-8 deg',
               'head AHEAD of the motion, 1-8 deg', 'REAL U-TURN: motion reverses around the hit'):
        n_, fa_, dt_ = classes[c_]
        if n_:
            print('  %-48s %5d  %8.1f%%  %8.1f%%' % (c_, n_, 100.0 * fa_ / n_, 100.0 * dt_ / n_))

    hl, nl = cos_hist(legit_cos)
    hs, ns_ = cos_hist(snap_cos)
    print('\ncos(residual, mouse motion), shares in bins [<-0.5 / -0.5..0 / 0..0.5 / >0.5], residual > 1 deg:')
    print('  real hits (n=%d):          %s' % (nl, hl))
    print('  simulated head snaps (n=%d): %s' % (ns_, hs))

    # per player + simulated cheater with limited FOV
    by_att = defaultdict(list)
    for a, v, t, x in ev:
        by_att[a].append((v, t, x))
    p_ev = 0.003
    print('\nper attacker, events above the FA0.3%% threshold (expected rate %.1f%%), binomial p-value:' % (100 * p_ev))
    for a, rows in sorted(by_att.items(), key=lambda kv: -len(kv[1])):
        k = sum(1 for _, _, x in rows if x > thr[0.003])
        print('  %d  n=%4d  above=%3d  p=%.2g' % (a, len(rows), k, binom_tail(k, len(rows), p_ev)))

    a_big = max(by_att, key=lambda a: len(by_att[a]))
    rows = by_att[a_big]
    print('\nsimulated cheater = attacker %d (n=%d hits) using silent head-snap on every hit whose' % (a_big, len(rows)))
    print('trajectory was within FOV of the head (other hits stay legit):')
    print('  FOV(deg) | hits snapped | events above thr | binomial p-value')
    snapped_llr = {}
    for (v, t, x) in rows:
        r0 = resid(ser[a_big], t)
        if r0 is None or t not in pos[a_big] or t not in pos[v]:
            continue
        hy, hp = v2.head_angles(pos[a_big][t], pos[v][t])
        tn = math.hypot(*v2.tan(vp.wrap(hy - r0[3]), hp - r0[4], r0[4]))
        old = inject_head(ser, pos, a_big, v, t, rng)
        if old is None:
            continue
        xs = llr_event(ser, pos, a_big, v, t, P)
        ser[a_big][t] = old
        if xs is not None:
            snapped_llr[(v, t)] = (tn, xs)
    for fov in (0, 1, 2, 3, 5, 10, 30, 90):
        k = ns = 0
        for (v, t, x) in rows:
            s = snapped_llr.get((v, t))
            use = x
            if s and s[0] <= fov:
                use = s[1]
                ns += 1
            k += use > thr[0.003]
        print('  %6d   |  %4d (%4.1f%%) |       %3d        |  %.2g' % (fov, ns, 100.0 * ns / len(rows), k, binom_tail(k, len(rows), p_ev)))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
