"""va_tune.py - SPSA tuning of the stacked silent-aim LLR + shot-tick anchoring, with cross-demo validation.

Changes vs va_llr.py
  * anchor: the snap rides the tick the weapon FIRES. Hitscan: fire tick == damage tick. Projectiles
    (rockets/pipes, lag 3..90 ticks): anchor at the attacker's last fire tick, aim target = where the
    victim actually was when the damage landed (so leading is credited).
  * hit points: head / chest / feet mixture, separate sigma + mixture weights per class (hitscan vs projectile)
  * 14 continuous parameters tuned by SPSA on demo TRAIN, scored on demos VAL at thresholds fixed on TRAIN.

Objective = mean true-positive rate at false-alarm 0.3%, 1%, 2% (thresholds from the real hits), averaged over
injected aimbot styles (head tight/loose, chest, feet) and both weapon classes.

    python va_tune.py train.csv train_events.csv  val1.csv val1_events.csv  [val2.csv val2_events.csv ...]
"""
import bisect
import csv
import math
import random
import sys
import time
from collections import defaultdict

import va_predict as vp
import va_silent as vs
import va_silent2 as v2
import va_llr as L

OFFS = (-2, -1, 0, 1, 2)
Z_OFF = (68.0, 48.0, 5.0)           # head, chest, feet relative to victim origin
PNAMES = ['nu', 'kappa', 'floor', 'wfb',
          'h.s_head', 'h.s_chest', 'h.s_feet', 'h.lw_head', 'h.lw_chest',
          'p.s_head', 'p.s_chest', 'p.s_feet', 'p.lw_head', 'p.lw_chest']
PNAMES += ['lw_gen', 'gen_R']
LO = [1.2, 0.4, 0.01, 0.0, 0.1, 0.3, 0.5, -3.0, -3.0, 0.1, 0.3, 0.5, -3.0, -3.0, -7.0, 8.0]
HI = [8.0, 3.0, 0.30, 1.5, 1.5, 4.0, 6.0, 3.0, 3.0, 1.5, 4.0, 6.0, 3.0, 3.0, 2.0, 90.0]
THETA0 = [2.5, 1.0, 0.03, 0.5, 0.4, 1.5, 1.5, 3.0, 3.0, 0.4, 1.5, 1.5, 3.0, 3.0, -4.0, 40.0]
CLASSES = (0,)          # 0 = hitscan-like (damage lands within 2 ticks of the shot); (0, 1) adds projectiles
GAMMA = 0.0             # personal-inertia exponent on the legit-noise scale (0 = off; set by va_inertia_eval.py)
SCALE_SOURCE = 'quiet'  # where legit-noise scales are measured: 'quiet' ticks or 'combat' ticks (around damage dealt)


# ---------------------------------------------------------------- data
class Demo(object):
    pass


def load_demo(csv_path, ev_path):
    d = Demo()
    d.ser = vs.load_series(csv_path)
    d.pos = v2.load_pos(csv_path)
    d.hurt = []
    fires = defaultdict(list)
    reset = defaultdict(list)
    with open(ev_path, newline='') as f:
        for r in csv.DictReader(f):
            t, a, k = int(r['tick']), int(r['actor']), r['kind']
            if k == 'hurt' and a and a != int(r['target']):
                d.hurt.append((t, a, int(r['target'])))
            elif k == 'fire' and a:
                fires[a].append(t)
            elif k in ('spawn', 'tele') and a:
                reset[a].append(t)
    for a in fires:
        fires[a].sort()
    d.fires = fires
    d.near_rs = defaultdict(set)
    for a, ts in reset.items():
        for t in ts:
            d.near_rs[a].update(range(t - vs.GUARD, t + vs.GUARD + 1))
    d.near_ev = defaultdict(set)
    for (t, a, v) in d.hurt:
        d.near_ev[a].update(range(t - 8, t + 9))
    for a, ts in fires.items():
        for t in ts:
            d.near_ev[a].update(range(t - 8, t + 9))
    return d


def shots(d):
    """-> list of (a, v, t_hurt, f_fire, cls) deduped per (attacker, shot, victim)."""
    out, seen = [], set()
    for (t, a, v) in d.hurt:
        fs = d.fires.get(a)
        if not fs or a not in d.ser or v not in d.ser:
            continue
        i = bisect.bisect_right(fs, t) - 1
        if i < 0 or t - fs[i] > 90:
            continue
        f = fs[i]
        if (a, f, v) in seen or f in d.near_rs[a] or f not in d.ser[a] or t not in d.pos[v]:
            continue
        seen.add((a, f, v))
        out.append((a, v, t, f, 0 if t - f <= 2 else 1))
    return out


def hitscan_damage_ticks(d):
    """attacker -> set of ticks where he dealt HITSCAN damage (damage within 2 ticks of his last shot)."""
    out = defaultdict(set)
    for (a, v, t, f, cls) in shots(d):
        if cls == 0:
            out[a].add(t)
    return out


def combat_ticks(d, sid, dmg_by, win=11, skip=2):
    """Ticks while the player is FIGHTING: within +-win ticks of hitscan damage he dealt, excluding +-skip around
    each damage tick (where a silent snap would sit), and away from spawns/teleports."""
    out = set()
    for t in dmg_by.get(sid, ()):
        out.update(range(t - win, t + win + 1))
    for t in dmg_by.get(sid, ()):
        for k in range(t - skip, t + skip + 1):
            out.discard(k)
    return sorted(k for k in out if k in d.ser[sid] and k not in d.near_rs[sid])


def scales_from(d):
    """Raw per-regime (along, across) legit scales (no floor). SCALE_SOURCE = 'quiet' (ordinary ticks + missed
    shots) or 'combat' (+-11 ticks around hitscan damage the player dealt, the damage tick itself excluded)."""
    acc = defaultdict(lambda: ([], []))
    hurt_by = defaultdict(set)
    for (t, a, v) in d.hurt:
        hurt_by[a].add(t)
    dmg_by = hitscan_damage_ticks(d) if SCALE_SOURCE == 'combat' else None
    for sid, sd in d.ser.items():
        if SCALE_SOURCE == 'combat':
            cand, miss = combat_ticks(d, sid, dmg_by), []
        else:
            cand = [t for t in sorted(sd)[::3] if t not in d.near_ev[sid] and t not in d.near_rs[sid]]
            miss = [t for t in d.fires.get(sid, []) if not any((t + o) in hurt_by[sid] for o in range(-4, 5))
                    and t not in d.near_rs[sid]]
        for t in cand + miss:
            r = L.resid(sd, t)
            if r:
                e, uh, nh, _, _, reg, dfb = r
                if dfb > 0.5:
                    continue
                acc[reg][0].append(abs(e[0] * uh[0] + e[1] * uh[1]))
                acc[reg][1].append(abs(e[0] * nh[0] + e[1] * nh[1]))
    S = {}
    for reg in range(4):
        a, b = sorted(acc[reg][0]), sorted(acc[reg][1])
        S[reg] = (a[len(a) // 2] / 0.75, b[len(b) // 2] / 0.75)
    return S


def record(d, a, v, t_imp, c0):
    """Cache geometry for the +-2 window around anchor c0: list of tuples (epar, eperp, dfb, reg, [3 hit vecs])."""
    out = []
    sd = d.ser[a]
    pv = d.pos[v].get(t_imp)
    if pv is None:
        return None
    for o in OFFS:
        c = c0 + o
        r = L.resid(sd, c)
        pa = d.pos[a].get(c)
        if r is None or pa is None:
            continue
        e, uh, nh, ty, tp, reg, dfb = r
        hv = []
        for zo in Z_OFF:
            hy, hp = v2.head_angles(pa, (pv[0], pv[1], pv[2] + zo - 68.0))
            hv.append(v2.tan(vp.wrap(hy - ty), hp - tp, tp))
        p_, n_ = sd.get(c - 1), sd.get(c + 1)
        spd = vp.gc_err(p_[0], p_[1], n_[0], n_[1]) / 2.0 if p_ and n_ else 0.0
        out.append((e[0] * uh[0] + e[1] * uh[1], e[0] * nh[0] + e[1] * nh[1], dfb, reg, e, hv,
                    getattr(d, 'inertia', {}).get(a, 1.0), spd, uh))
    return out or None


EMP_BASIS = 'motion'    # 'motion' = along/across, 'axis' = horizontal/vertical, 'motion_orient' = along/across
                        # with separate densities for mostly-horizontal and mostly-vertical mouse motion


def emp_channels(e, uh, ep, en):
    """-> (x1, x2, orient) for the chosen basis."""
    if EMP_BASIS == 'axis':
        return e[0], e[1], 0
    orient = 1 if (EMP_BASIS == 'motion_orient' and abs(uh[1]) > 0.5) else 0
    return ep, en, orient


# ---------------------------------------------------------------- empirical combat H0 (H0_MODE = 'emp')
H0_MODE = 't'
EMP = None
EMP_BINS = [(0, 0.25), (0.25, 0.5), (0.5, 1), (1, 2), (2, 4), (4, 6), (6, 10), (10, 1e9)]


class EmpDensity(object):
    """Density of |x| from samples: log-spaced histogram body + Pareto tail beyond p99 (Hill estimate)."""

    def __init__(self, xs, nb=25):
        xs = sorted(abs(x) for x in xs)
        self.n = len(xs)
        self.lo, self.hi = 1e-3, 90.0
        self.edges = [0.0] + [self.lo * (self.hi / self.lo) ** (i / (nb - 1.0)) for i in range(nb)]
        cnt = [0.5] * (len(self.edges) - 1)
        for x in xs:
            k = bisect.bisect_right(self.edges, x) - 1
            cnt[min(max(k, 0), len(cnt) - 1)] += 1
        tot = sum(cnt)
        self.logf = [math.log(cnt[i] / (tot * max(1e-9, self.edges[i + 1] - self.edges[i]))) for i in range(len(cnt))]
        k99 = int(self.n * 0.99)
        self.xt = max(1e-3, xs[k99]) if self.n else 1.0
        top = [x for x in xs[k99:] if x > self.xt]
        self.alpha = (len(top) / sum(math.log(x / self.xt) for x in top)) if top else 3.0
        self.alpha = min(8.0, max(1.0, self.alpha))
        self.ftail = math.log(0.01) + math.log(self.alpha / self.xt)      # density at xt for the tail

    def logpdf(self, x):
        x = abs(x)
        if x > self.xt:
            return self.ftail - (self.alpha + 1.0) * math.log(x / self.xt)
        k = bisect.bisect_right(self.edges, x) - 1
        return self.logf[min(max(k, 0), len(self.logf) - 1)]


def emp_from(demos):
    """Combat-tick residual densities (along, across) per speed bin, same counterfactual as the detector."""
    al, ac = defaultdict(list), defaultdict(list)
    for d in demos:
        dmg = hitscan_damage_ticks(d)
        for a, sd in d.ser.items():
            for t in combat_ticks(d, a, dmg):
                r = L.resid(sd, t)
                p_, n_ = sd.get(t - 1), sd.get(t + 1)
                if r is None or p_ is None or n_ is None:
                    continue
                e, uh, nh = r[0], r[1], r[2]
                v = vp.gc_err(p_[0], p_[1], n_[0], n_[1]) / 2.0
                b = next(i for i, (lo, hi) in enumerate(EMP_BINS) if lo <= v < hi)
                x1, x2, o = emp_channels(e, uh, e[0] * uh[0] + e[1] * uh[1], e[0] * nh[0] + e[1] * nh[1])
                al[(b, o)].append(x1)
                ac[(b, o)].append(x2)
    out = {}
    for o in (0, 1):
        for b in range(len(EMP_BINS)):
            # thin bins borrow from neighbouring speed bins (and the other orientation) so every cell is usable
            sa, sc = list(al[(b, o)]), list(ac[(b, o)])
            for bb in (b - 1, b + 1):
                if len(sa) < 300 and 0 <= bb < len(EMP_BINS):
                    sa += al[(bb, o)]
                    sc += ac[(bb, o)]
            if len(sa) < 300:
                sa += al[(b, 1 - o)]
                sc += ac[(b, 1 - o)]
            if not sa:
                continue
            da, dc = EmpDensity(sa), EmpDensity(sc)
            med = sorted(abs(x) for x in sa)[len(sa) // 2]
            out[(b, o)] = (da, dc, max(0.05, med))
    return out


def inject(d, a, v, t_imp, c0, point, sigma, rng):
    if point == 'spike':            # generic override: m degrees from the trajectory, random direction
        r = L.resid(d.ser[a], c0)
        if r is None:
            return None
        ph = rng.uniform(0, 2 * math.pi)
        ty, tp = r[3], r[4]
        old = d.ser[a][c0]
        d.ser[a][c0] = (ty + sigma * math.cos(ph) / max(0.2, math.cos(math.radians(tp))),
                        max(-89.0, min(89.0, tp + sigma * math.sin(ph))))
        return old
    pa, pv = d.pos[a].get(c0), d.pos[v].get(t_imp)
    if pa is None or pv is None:
        return None
    hy, hp = v2.head_angles(pa, (pv[0], pv[1], pv[2] + Z_OFF[point] - 68.0))
    new = (hy + rng.gauss(0, sigma) / max(0.2, math.cos(math.radians(hp))),
           max(-89.0, min(89.0, hp + rng.gauss(0, sigma))))
    old = d.ser[a][c0]
    d.ser[a][c0] = new
    return old


STYLES = {0: [(0, 0.3), (0, 1.0), (1, 0.8),          # hitscan: head tight, head loose, chest
              ('spike', 3.0), ('spike', 10.0), ('spike', 25.0)],   # + generic unaimed overrides
          1: [(2, 1.0), (1, 1.0), (0, 1.0)]}        # projectile: feet, chest, head


def build_caches(d, rng, per_class=8000, old_anchor=False):
    """-> real[cls] = [rec], inj[cls] = [rec]. old_anchor: window at the damage tick but snap at fire tick."""
    sh = shots(d)
    rng.shuffle(sh)
    real, inj = {0: [], 1: []}, {0: [], 1: []}
    for (a, v, t, f, cls) in sh:
        if len(real[cls]) >= per_class:
            continue
        anchor = t if old_anchor else f
        rr = record(d, a, v, t, anchor)
        if rr is None:
            continue
        real[cls].append(rr)
        for (pt, sg) in rng.sample(STYLES[cls], len(STYLES[cls]) if cls == 0 else 2):
            old = inject(d, a, v, t, f, pt, sg, rng)
            if old is None:
                continue
            ri = record(d, a, v, t, anchor)
            d.ser[a][f] = old
            if ri:
                inj[cls].append(ri)
    return real, inj


# ---------------------------------------------------------------- model
def logt(x, s, nu, c0):
    return c0 - math.log(s) - (nu + 1) / 2 * math.log(1 + (x / s) ** 2 / nu)


def llr_rec(rec, th, S, cls):
    nu = th[0]
    c0 = math.lgamma((nu + 1) / 2) - math.lgamma(nu / 2) - 0.5 * math.log(nu * math.pi)
    kappa, floor, wfb = th[1], th[2], th[3]
    b = 4 if cls == 0 else 9
    sg = (th[b], th[b + 1], th[b + 2])
    lw = (th[b + 3], th[b + 4], 0.0, th[14])        # head, chest, feet, generic "anywhere" override
    m = max(lw)
    z = sum(math.exp(x - m) for x in lw)
    lwn = [x - m - math.log(z) for x in lw]
    gen_R = th[15]
    gen_term = lwn[3] - math.log(math.pi * gen_R * gen_R)
    best = -1e18
    for item in rec:
        ep, en, dfb, reg, e, hv = item[:6]
        kin = (item[6] ** GAMMA) if (len(item) > 6 and GAMMA) else 1.0     # personal inertia (va_inertia)
        if H0_MODE == 'emp' and EMP is not None and len(item) > 8:
            b = next(i for i, (lo, hi) in enumerate(EMP_BINS) if lo <= item[7] < hi)
            x1, x2, o = emp_channels(e, item[8], ep, en)
            da, dc, med = EMP.get((b, o)) or EMP.get((b, 0))
            k = kin * math.hypot(1.0, wfb * dfb / med)                       # trust + inertia widen the density
            l0 = da.logpdf(x1 / k) + dc.logpdf(x2 / k) - 2.0 * math.log(k) - 2.0 * math.log(2.0)
        else:
            sp = math.hypot(max(floor, kappa * S[reg][0] * kin), wfb * dfb)
            sn = math.hypot(max(floor, kappa * S[reg][1] * kin), wfb * dfb)
            l0 = logt(ep, sp, nu, c0) + logt(en, sn, nu, c0)
        terms = []
        for k in range(3):
            s2 = sg[k] * sg[k]
            dx, dy = e[0] - hv[k][0], e[1] - hv[k][1]
            terms.append(lwn[k] - math.log(2 * math.pi * s2) - (dx * dx + dy * dy) / (2 * s2))
        if e[0] * e[0] + e[1] * e[1] <= gen_R * gen_R:
            terms.append(gen_term)
        mm = max(terms)
        l1 = mm + math.log(sum(math.exp(x - mm) for x in terms))
        if l1 - l0 > best:
            best = l1 - l0
    return best


def evaluate(th, S, real, inj, fas=(0.003, 0.01, 0.02)):
    """-> (J, detail) ; thresholds from the real LLRs of each class."""
    tot, det = 0.0, {}
    for cls in CLASSES:
        lr = sorted(llr_rec(r, th, S, cls) for r in real[cls])
        li = [llr_rec(r, th, S, cls) for r in inj[cls]]
        tp = []
        for fa in fas:
            thr = lr[min(len(lr) - 1, int(len(lr) * (1 - fa)))]
            tp.append(sum(1 for x in li if x > thr) / max(1, len(li)))
        det[cls] = tp
        tot += sum(tp) / len(tp)
    return tot / len(CLASSES), det


def apply_thresholds(th, S, real_tr, inj_va, real_va):
    """Fixed thresholds from TRAIN real hits -> realised FA on VAL real hits, TPR on VAL injected."""
    out = {}
    for cls in CLASSES:
        lr = sorted(llr_rec(r, th, S, cls) for r in real_tr[cls])
        lv = [llr_rec(r, th, S, cls) for r in real_va[cls]]
        li = [llr_rec(r, th, S, cls) for r in inj_va[cls]]
        row = []
        for fa in (0.003, 0.01, 0.02):
            thr = lr[min(len(lr) - 1, int(len(lr) * (1 - fa)))]
            row.append((sum(1 for x in lv if x > thr) / max(1, len(lv)), sum(1 for x in li if x > thr) / max(1, len(li))))
        out[cls] = row
    return out


def spsa(S, real, inj, iters, seed):
    rng = random.Random(seed)
    n = len(THETA0)
    u = [(THETA0[i] - LO[i]) / (HI[i] - LO[i]) for i in range(n)]       # unit box

    def th_of(x):
        return [LO[i] + min(1.0, max(0.0, x[i])) * (HI[i] - LO[i]) for i in range(n)]
    best, bj = u[:], evaluate(th_of(u), S, real, inj)[0]
    a0, c0, A = 0.25, 0.08, iters * 0.1
    t0 = time.time()
    for k in range(1, iters + 1):
        ak = a0 / (k + A) ** 0.602
        ck = c0 / k ** 0.101
        delta = [rng.choice((-1.0, 1.0)) for _ in range(n)]
        jp = evaluate(th_of([u[i] + ck * delta[i] for i in range(n)]), S, real, inj)[0]
        jm = evaluate(th_of([u[i] - ck * delta[i] for i in range(n)]), S, real, inj)[0]
        g = [(jp - jm) / (2 * ck * delta[i]) for i in range(n)]
        u = [min(1.0, max(0.0, u[i] + ak * g[i])) for i in range(n)]      # ascent (maximise J)
        if k % 5 == 0 or k == iters:
            j = evaluate(th_of(u), S, real, inj)[0]
            if j > bj:
                best, bj = u[:], j
            print('  iter %3d  J=%.4f  best=%.4f  (%.0fs)' % (k, j, bj, time.time() - t0), flush=True)
    return th_of(best), bj


def main(argv):
    iters = 60
    if '--iters' in argv:
        i = argv.index('--iters')
        iters = int(argv[i + 1])
        del argv[i:i + 2]
    pairs = [(argv[i], argv[i + 1]) for i in range(0, len(argv), 2)]
    rng = random.Random(1)
    print('loading train %s' % pairs[0][0].split('\\')[-1])
    tr = load_demo(*pairs[0])
    S = scales_from(tr)
    print('legit scales (along, across) per regime: ' + '  '.join('%s %.3f/%.3f' % (vs.RNAME[r], S[r][0], S[r][1]) for r in range(4)))
    real_tr, inj_tr = build_caches(tr, rng)
    print('train: hitscan-like %d real / %d inj ; projectile %d real / %d inj' % (
        len(real_tr[0]), len(inj_tr[0]), len(real_tr[1]), len(inj_tr[1])))
    real_va, inj_va = {0: [], 1: []}, {0: [], 1: []}
    for p in pairs[1:]:
        dv = load_demo(*p)
        r_, i_ = build_caches(dv, random.Random(2))
        for c in (0, 1):
            real_va[c] += r_[c]
            inj_va[c] += i_[c]
    print('validation: hitscan-like %d real / %d inj ; projectile %d real / %d inj' % (
        len(real_va[0]), len(inj_va[0]), len(real_va[1]), len(inj_va[1])))

    def show(tag, th):
        j, det = evaluate(th, S, real_tr, inj_tr)
        print('%-34s train J=%.3f | hitscan TPR at FA .3/1/2%%: %s' % (
            tag, j, '/'.join('%3.0f' % (100 * x) for x in det[0])))
        return j

    print('\n--- baseline settings (current model, hitscan only) ---')
    show('theta0', THETA0)

    print('\n--- SPSA (%d iterations x 3 restarts, hitscan only) ---' % iters)
    runs = []
    for seed in (7, 8, 9):
        print(' restart seed %d' % seed)
        runs.append(spsa(S, real_tr, inj_tr, iters, seed))
    best, bj = max(runs, key=lambda r: r[1])
    show('SPSA best', best)
    print('\ntuned parameters (p.* are unused in hitscan-only mode):')
    for nme, a0_, b_ in list(zip(PNAMES, THETA0, best))[:9] + list(zip(PNAMES, THETA0, best))[14:]:
        print('  %-10s %8.3f -> %8.3f' % (nme, a0_, b_))
    import json
    out_json = {'_note': 'SPSA-tuned stacked silent-aim LLR, hitscan-like hits, incl. generic override component. '
                         'Produced by ml/va_tune.py (styles: head tight/loose, chest, spikes 3/10/25 deg).',
                'nu': best[0], 'kappa': best[1], 'floor': best[2], 'wfb': best[3],
                'sigma_head': best[4], 'sigma_chest': best[5], 'sigma_feet': best[6],
                'logit_weight_head': best[7], 'logit_weight_chest': best[8], 'logit_weight_feet': 0.0,
                'logit_weight_generic': best[14], 'generic_radius': best[15]}
    json.dump(out_json, open(r'C:\gitProjects\amalgam\ml\va_params_hitscan_v2.json', 'w'), indent=2)

    print('\n--- generalisation: thresholds fixed on TRAIN, applied to VALIDATION demos ---')
    for tag, th in (('theta0', THETA0), ('SPSA', best)):
        o = apply_thresholds(th, S, real_tr, inj_va, real_va)
        for cls, nm in [(c_, 'hitscan-like' if c_ == 0 else 'projectile') for c_ in CLASSES]:
            print('  %-7s %-13s ' % (tag, nm) + '   '.join(
                'FA<=%s: realised %.1f%%, TPR %3.0f%%' % (fa, 100 * r[0], 100 * r[1])
                for fa, r in zip(('.3%', '1%', '2%'), o[cls])))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
