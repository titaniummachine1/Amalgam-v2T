"""va_testmix.py - realistic mixed test: ~10% of hitscan shots get a fake silent aimbot, the rest stay legit.

Every hitscan shot is scored (hits against the real victim, misses against the nearest opponent). A share of
shots is injected, spaced >= 20 ticks apart per player; legit shots within 6 ticks of an injection are excluded
from false-alarm accounting (their window contains the fake snap).

Injected case mix (shares of the injected shots, editable in CASES):
  on HITS   head snap 0.3 deg / chest snap 0.8 / sloppy head 1.5 / 1-tick linger (held 2 ticks) / 2-tick linger
  on MISSES one-tick snap of exactly 1 / 5 / 10 / 20 deg toward the opponent's head (stops on the head if closer)

Thresholds come from a CALIBRATION demo with no injection, separately for hits and misses, at FA 0.3% and 1%.

    python va_testmix.py params.json calib.csv calib_ev.csv --group NAME csv ev [csv ev ...] [--group NAME2 ...]
"""
import math
import random
import sys
from collections import defaultdict

import va_predict as vp
import va_silent2 as v2
import va_llr as L
import va_tune as T
import va_stress as VS
import va_audit as VA

INJ_FRAC = 0.10
CASES = [  # name, kind, share of injected shots
    ('hit: head snap 0.3deg', 'hit', 0.33),
    ('hit: chest snap 0.8deg', 'hit', 0.15),
    ('hit: sloppy head 1.5deg', 'hit', 0.15),
    ('hit: 1-tick linger', 'hit', 0.03),
    ('hit: 2-tick linger', 'hit', 0.02),
    ('miss: snap 1deg', 'miss', 0.08),
    ('miss: snap 5deg', 'miss', 0.08),
    ('miss: snap 10deg', 'miss', 0.08),
    ('miss: snap 20deg', 'miss', 0.08),
]


def collect_shots(d):
    """-> list of dicts: kind, a, v, t (impact), f (shot tick)."""
    out = []
    for (a, v, t, f, cls) in T.shots(d):
        if cls == 0:
            out.append({'kind': 'hit', 'a': a, 'v': v, 't': t, 'f': f})
    hurt_by = defaultdict(set)
    for (t, a, v) in d.hurt:
        hurt_by[a].add(t)
    for a, fs in d.fires.items():
        if a not in d.ser:
            continue
        for f in fs:
            if f not in d.ser[a] or f in d.near_rs[a] or any((f + o) in hurt_by[a] for o in range(-4, 5)):
                continue
            v = VA.nearest_opponent(d, a, f)
            if v is not None and f in d.pos[v]:
                out.append({'kind': 'miss', 'a': a, 'v': v, 't': f, 'f': f})
    return out


def score(d, s, th, S):
    rec = T.record(d, s['a'], s['v'], s['t'], s['f'])
    return T.llr_rec(rec, th, S, 0) if rec else None


def head_angle(d, a, v, t, c, zoff, sigma, rng):
    return VS.point_angle(d, a, v, t, c, zoff, sigma, rng)


def make_overrides(d, s, case, rng):
    a, v, t, f = s['a'], s['v'], s['t'], s['f']
    if case.startswith('hit: head'):
        return {f: head_angle(d, a, v, t, f, 68.0, 0.3, rng)}
    if case.startswith('hit: chest'):
        return {f: head_angle(d, a, v, t, f, 48.0, 0.8, rng)}
    if case.startswith('hit: sloppy'):
        return {f: head_angle(d, a, v, t, f, 68.0, 1.5, rng)}
    if case.startswith('hit: 1-tick'):
        return {f + i: head_angle(d, a, v, t, f, 68.0, 0.3, rng) for i in range(2)}
    if case.startswith('hit: 2-tick'):
        return {f + i: head_angle(d, a, v, t, f, 68.0, 0.3, rng) for i in range(3)}
    if case.startswith('miss: snap'):
        deg = float(case.split()[2].replace('deg', ''))
        r = L.resid(d.ser[a], f)
        pa, pv = d.pos[a].get(f), d.pos[v].get(t)
        if r is None or pa is None or pv is None:
            return None
        ty, tp = r[3], r[4]
        hy, hp = v2.head_angles(pa, pv)
        tv = v2.tan(vp.wrap(hy - ty), hp - tp, tp)
        n = math.hypot(*tv)
        if n < 1e-6:
            return None
        m = min(deg, n)
        return {f: VS.ang_from_tangent(ty, tp, tv[0] / n * m, tv[1] / n * m)}
    return None


def run_group(name, demos, th, S, thr, rng):
    res = defaultdict(lambda: [0, 0, 0])          # case -> [n, det@.3, det@1]
    fp = {'hit': [0, 0, 0], 'miss': [0, 0, 0]}    # kind -> [n_clean, fa@.3, fa@1]
    for d in demos:
        shots = collect_shots(d)
        rng.shuffle(shots)
        n_inj = int(len(shots) * INJ_FRAC)
        pools = {'hit': [s for s in shots if s['kind'] == 'hit'], 'miss': [s for s in shots if s['kind'] == 'miss']}
        taken = defaultdict(list)                  # attacker -> injected ticks
        plan = []
        for case, kind, share in CASES:
            want = max(1, int(round(n_inj * share)))
            got = 0
            for s in pools[kind]:
                if got >= want:
                    break
                if s.get('case') or any(abs(s['f'] - x) < 20 for x in taken[s['a']]):
                    continue
                ov = make_overrides(d, s, case, rng)
                if not ov or any(v_ is None for v_ in ov.values()) or any(k not in d.ser[s['a']] for k in ov):
                    continue
                s['case'] = case
                s['ov'] = ov
                taken[s['a']].append(s['f'])
                plan.append(s)
                got += 1
        olds = []
        for s in plan:
            sd = d.ser[s['a']]
            for k, val in s['ov'].items():
                olds.append((sd, k, sd[k]))
                sd[k] = val
        for s in shots:
            x = score(d, s, th, S)
            if x is None:
                continue
            tk = thr[s['kind']]
            if s.get('case'):
                r = res[s['case']]
                r[0] += 1
                r[1] += x > tk[0]
                r[2] += x > tk[1]
            elif not any(abs(s['f'] - y) <= 6 for y in taken[s['a']]):
                q = fp[s['kind']]
                q[0] += 1
                q[1] += x > tk[0]
                q[2] += x > tk[1]
        for sd, k, val in reversed(olds):
            sd[k] = val
    n_case = sum(r[0] for r in res.values())
    n_clean = fp['hit'][0] + fp['miss'][0]
    print('\n=== %s: %d scored shots, %d injected (%.1f%%), %d clean legit shots ===' % (
        name, n_case + n_clean, n_case, 100.0 * n_case / max(1, n_case + n_clean), n_clean))
    for kind in ('hit', 'miss'):
        q = fp[kind]
        if q[0]:
            print('  legit %-4s n=%5d   false alarms at FA .3%%/1%% thresholds: %.2f%% / %.2f%%' % (
                kind, q[0], 100.0 * q[1] / q[0], 100.0 * q[2] / q[0]))
    print('  %-26s %5s  %8s  %8s' % ('injected case', 'n', 'det@.3%', 'det@1%'))
    for case, kind, share in CASES:
        r = res[case]
        if r[0]:
            print('  %-26s %5d  %7.1f%%  %7.1f%%' % (case, r[0], 100.0 * r[1] / r[0], 100.0 * r[2] / r[0]))
    for k, lab in ((1, '0.3%'), (2, '1%')):
        tp_ = sum(r[k] for r in res.values())
        fp_ = fp['hit'][k] + fp['miss'][k]
        print('  overall at %-4s threshold: recall %.1f%%, flagged %d (true %d, false %d) -> precision %.1f%%' % (
            lab, 100.0 * tp_ / max(1, n_case), tp_ + fp_, tp_, fp_, 100.0 * tp_ / max(1, tp_ + fp_)))


PAIRED_FRAC = 0.60


def run_group_paired(name, demos, th, S, thr, rng):
    """Paired design: EVERY shot is scored untouched; ~60% of shots are additionally scored with a fake snap
    injected (one at a time, restored right after), so each fake is compared with the same real behaviour."""
    hit_cases = [(c, w) for c, k, w in CASES if k == 'hit']
    miss_cases = [(c, w) for c, k, w in CASES if k == 'miss']

    def pick(cases):
        r = rng.random() * sum(w for _, w in cases)
        for c, w in cases:
            r -= w
            if r <= 0:
                return c
        return cases[-1][0]

    res = defaultdict(lambda: [0, 0, 0, 0, []])   # case -> [n, det@.3, det@1, inj>clean, deltas]
    clean = {'hit': [0, 0, 0], 'miss': [0, 0, 0]}
    for d in demos:
        for s in collect_shots(d):
            x0 = score(d, s, th, S)
            if x0 is None:
                continue
            tk = thr[s['kind']]
            q = clean[s['kind']]
            q[0] += 1
            q[1] += x0 > tk[0]
            q[2] += x0 > tk[1]
            if rng.random() >= PAIRED_FRAC:
                continue
            case = pick(hit_cases if s['kind'] == 'hit' else miss_cases)
            ov = make_overrides(d, s, case, rng)
            sd = d.ser[s['a']]
            if not ov or any(v_ is None for v_ in ov.values()) or any(k not in sd for k in ov):
                continue
            old = {k: sd[k] for k in ov}
            for k, val in ov.items():
                sd[k] = val
            x1 = score(d, s, th, S)
            for k, val in old.items():
                sd[k] = val
            if x1 is None:
                continue
            r = res[case]
            r[0] += 1
            r[1] += x1 > tk[0]
            r[2] += x1 > tk[1]
            r[3] += x1 > x0
            r[4].append(x1 - x0)
    n_inj = sum(r[0] for r in res.values())
    n_cl = clean['hit'][0] + clean['miss'][0]
    print('\n=== %s (paired): %d real shots scored clean, %d of them also scored with a fake snap (%.0f%%) ===' % (
        name, n_cl, n_inj, 100.0 * n_inj / max(1, n_cl)))
    for kind in ('hit', 'miss'):
        q = clean[kind]
        if q[0]:
            print('  untouched %-4s n=%5d   flagged at FA .3%%/1%% thresholds: %.2f%% / %.2f%%' % (
                kind, q[0], 100.0 * q[1] / q[0], 100.0 * q[2] / q[0]))
    print('  %-26s %5s %6s  %8s  %8s  %12s  %14s' % ('fake case', 'n', 'share', 'det@.3%', 'det@1%', 'fake>clean', 'median LLR up'))
    for case, kind, _ in CASES:
        r = res[case]
        if r[0]:
            dl = sorted(r[4])
            print('  %-26s %5d %5.1f%%  %7.1f%%  %7.1f%%  %11.1f%%  %+13.1f' % (
                case, r[0], 100.0 * r[0] / n_inj, 100.0 * r[1] / r[0], 100.0 * r[2] / r[0], 100.0 * r[3] / r[0], dl[len(dl) // 2]))
    for k, lab in ((1, '0.3%'), (2, '1%')):
        tpr = sum(r[k] for r in res.values()) / max(1, n_inj)
        fpr = (clean['hit'][k] + clean['miss'][k]) / max(1, n_cl)
        prec = ' '.join('%s cheat-share -> precision %.1f%%;' % (lab_, 100.0 * pi * tpr / max(1e-12, pi * tpr + (1 - pi) * fpr))
                        for pi, lab_ in ((0.6, '60%'), (0.1, '10%'), (0.01, '1%')))
        print('  at %-4s threshold: recall %.1f%%, false-alarm %.2f%% | %s' % (lab, 100 * tpr, 100 * fpr, prec))


def main(argv):
    th = VS.theta_from(argv[0])
    calib = T.load_demo(argv[1], argv[2])
    S = T.scales_from(calib)
    cs = collect_shots(calib)
    thr = {}
    for kind in ('hit', 'miss'):
        v = sorted(x for x in (score(calib, s, th, S) for s in cs if s['kind'] == kind) if x is not None)
        thr[kind] = (v[int(len(v) * 0.997)], v[int(len(v) * 0.99)])
        print('calibration %-4s n=%5d  thresholds FA .3%% = %.2f   FA 1%% = %.2f' % (kind, len(v), thr[kind][0], thr[kind][1]))
    groups, cur = [], None
    i = 3
    while i < len(argv):
        if argv[i] == '--prevalence10':
            i += 1
            continue
        if argv[i] == '--group':
            cur = (argv[i + 1], [])
            groups.append(cur)
            i += 2
        else:
            cur[1].append((argv[i], argv[i + 1]))
            i += 2
    rng = random.Random(33)
    for name, pairs in groups:
        demos = [T.load_demo(c, e) for c, e in pairs]
        if '--prevalence10' in sys.argv:
            run_group(name, demos, th, S, thr, rng)
        else:
            run_group_paired(name, demos, th, S, thr, rng)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
