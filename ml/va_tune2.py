"""va_tune2.py - SPSA on the paired fake-snap mix (hits + misses), shuffled train/val split, vs the GitHub rule.

Data: all hitscan shots (hits vs real victim, misses vs nearest opponent) from the TRAIN demos, shuffled and split
70/30 into train / validation shots; plus HOLDOUT demos never touched during tuning. 60% of shots also get a paired
fake (cases from va_testmix.CASES: head/chest/sloppy/1-tick/2-tick linger on hits, 1/5/10/20 deg snaps on misses).

Objective: macro-average over fake cases of the detection rate at FA 0.3% and 1% (thresholds per shot kind,
from the clean twins). The GitHub rule (demo-analysis teltta/angle_history, 10 deg / 0.5 deg / 4-tick window)
is scored on exactly the same clean and fake shots.

    python va_tune2.py params.json --train csv ev [csv ev ...] --holdout csv ev [...] [--iters 120]
"""
import math
import random
import sys
import time
from collections import defaultdict

import va_tune as T
import va_testmix as TM
import va_compare as VC
import va_stress as VS

FRAC_FAKE = 0.60
MAX_MISSES_PER_DEMO = 5000
CASE_NAMES = [c for c, _, _ in TM.CASES]


def pick(rng, kind):
    cases = [(c, w) for c, k, w in TM.CASES if k == kind]
    r = rng.random() * sum(w for _, w in cases)
    for c, w in cases:
        r -= w
        if r <= 0:
            return c
    return cases[-1][0]


def items_from(d, rng):
    shots = TM.collect_shots(d)
    hits = [s for s in shots if s['kind'] == 'hit']
    misses = [s for s in shots if s['kind'] == 'miss']
    rng.shuffle(misses)
    out = []
    for s in hits + misses[:MAX_MISSES_PER_DEMO]:
        sd = d.ser[s['a']]
        rec0 = T.record(d, s['a'], s['v'], s['t'], s['f'])
        if not rec0:
            continue
        it = {'kind': s['kind'], 'rec': rec0, 'gh': VC.baseline(sd, s['f']), 'fake': None}
        if rng.random() < FRAC_FAKE:
            case = pick(rng, s['kind'])
            ov = TM.make_overrides(d, s, case, rng)
            if ov and all(v is not None for v in ov.values()) and all(k in sd for k in ov):
                old = {k: sd[k] for k in ov}
                for k, val in ov.items():
                    sd[k] = val
                rec1 = T.record(d, s['a'], s['v'], s['t'], s['f'])
                gh1 = VC.baseline(sd, s['f'])
                for k, val in old.items():
                    sd[k] = val
                if rec1:
                    it['fake'] = (case, rec1, gh1)
        out.append(it)
    return out


def llr_all(th, S, items):
    return [(T.llr_rec(it['rec'], th, S, 0), T.llr_rec(it['fake'][1], th, S, 0) if it['fake'] else None) for it in items]


def thresholds(items, sc, fas):
    thr = {}
    for kind in ('hit', 'miss'):
        v = sorted(c for it, (c, _) in zip(items, sc) if it['kind'] == kind)
        thr[kind] = [v[min(len(v) - 1, int(len(v) * (1 - f)))] for f in fas]
    return thr


def detect_table(items, sc, thr, nf):
    det = defaultdict(lambda: [0] + [0] * nf)
    fa = {'hit': [0] + [0] * nf, 'miss': [0] + [0] * nf}
    for it, (c, f) in zip(items, sc):
        q = fa[it['kind']]
        q[0] += 1
        for k in range(nf):
            q[1 + k] += c > thr[it['kind']][k]
        if f is not None:
            r = det[it['fake'][0]]
            r[0] += 1
            for k in range(nf):
                r[1 + k] += f > thr[it['kind']][k]
    return det, fa


def objective(th, S, items, fas=(0.003, 0.01)):
    sc = llr_all(th, S, items)
    thr = thresholds(items, sc, fas)
    det, _ = detect_table(items, sc, thr, len(fas))
    rates = [sum(r[1:]) / (len(fas) * r[0]) for r in det.values() if r[0]]
    return sum(rates) / max(1, len(rates))


def spsa(S, items, theta0, iters, seed):
    rng = random.Random(seed)
    n = len(theta0)
    u = [(theta0[i] - T.LO[i]) / (T.HI[i] - T.LO[i]) for i in range(n)]
    th_of = lambda x: [T.LO[i] + min(1.0, max(0.0, x[i])) * (T.HI[i] - T.LO[i]) for i in range(n)]
    best, bj = u[:], objective(th_of(u), S, items)
    a0, c0, A = 0.25, 0.08, iters * 0.1
    t0 = time.time()
    for k in range(1, iters + 1):
        ak, ck = a0 / (k + A) ** 0.602, c0 / k ** 0.101
        dl = [rng.choice((-1.0, 1.0)) for _ in range(n)]
        jp = objective(th_of([u[i] + ck * dl[i] for i in range(n)]), S, items)
        jm = objective(th_of([u[i] - ck * dl[i] for i in range(n)]), S, items)
        u = [min(1.0, max(0.0, u[i] + ak * (jp - jm) / (2 * ck * dl[i]))) for i in range(n)]
        if k % 10 == 0 or k == iters:
            j = objective(th_of(u), S, items)
            if j > bj:
                best, bj = u[:], j
            print('  iter %3d  J=%.4f  best=%.4f  (%.0fs)' % (k, j, bj, time.time() - t0), flush=True)
    return th_of(best), bj


def report(tag, th, S, train_items, eval_items, fas=(0.001, 0.003, 0.01)):
    """Thresholds fixed from TRAIN clean shots; also a threshold matched to the GitHub rule's train false-alarm rate."""
    sct = llr_all(th, S, train_items)
    thr = thresholds(train_items, sct, fas)
    # matched to GitHub rule's realised FA on train, per kind
    gh_fa = {k: (sum(1 for it in train_items if it['kind'] == k and it['gh']) /
                 max(1, sum(1 for it in train_items if it['kind'] == k))) for k in ('hit', 'miss')}
    for kind in ('hit', 'miss'):
        v = sorted(c for it, (c, _) in zip(train_items, sct) if it['kind'] == kind)
        thr[kind].append(v[-1] + 1e-6 if gh_fa[kind] == 0 else v[min(len(v) - 1, int(len(v) * (1 - gh_fa[kind])))])
    sce = llr_all(th, S, eval_items)
    det, fa = detect_table(eval_items, sce, thr, len(fas) + 1)
    return det, fa, gh_fa


def github_table(items):
    det = defaultdict(lambda: [0, 0])
    fa = {'hit': [0, 0], 'miss': [0, 0]}
    for it in items:
        q = fa[it['kind']]
        q[0] += 1
        q[1] += bool(it['gh'])
        if it['fake']:
            r = det[it['fake'][0]]
            r[0] += 1
            r[1] += bool(it['fake'][2])
    return det, fa


def print_compare(title, eval_items, rows):
    print('\n=== %s ===' % title)
    ghd, ghf = github_table(eval_items)
    print('  clean shots flagged (false alarms):  hits n=%d  misses n=%d' % (ghf['hit'][0], ghf['miss'][0]))
    print('    %-34s hits %.2f%%  misses %.2f%%' % ('GitHub rule', 100.0 * ghf['hit'][1] / max(1, ghf['hit'][0]),
                                                  100.0 * ghf['miss'][1] / max(1, ghf['miss'][0])))
    for tag, det, fa in rows:
        for k, lab in enumerate(('FA0.1%', 'FA0.3%', 'FA1%', 'GH-matched')):
            print('    %-34s hits %.2f%%  misses %.2f%%' % ('%s @%s thr' % (tag, lab), 100.0 * fa['hit'][1 + k] / max(1, fa['hit'][0]),
                                                          100.0 * fa['miss'][1 + k] / max(1, fa['miss'][0])))
    hdr = '  %-26s %5s  %8s' % ('fake case', 'n', 'GitHub')
    for tag, _, _ in rows:
        hdr += '  %s@.1%%  %s@.3%%  %s@GH' % (tag, tag, tag)
    print(hdr)
    for case in CASE_NAMES:
        n = ghd[case][0]
        if not n:
            continue
        line = '  %-26s %5d  %7.1f%%' % (case, n, 100.0 * ghd[case][1] / n)
        for tag, det, fa in rows:
            r = det[case]
            line += '  %7.1f%% %7.1f%% %7.1f%%' % (100.0 * r[1] / r[0], 100.0 * r[2] / r[0], 100.0 * r[4] / r[0])
        print(line)
    tot = sum(ghd[c][0] for c in CASE_NAMES)
    line = '  %-26s %5d  %7.1f%%' % ('ALL fakes', tot, 100.0 * sum(ghd[c][1] for c in CASE_NAMES) / max(1, tot))
    for tag, det, fa in rows:
        line += '  %7.1f%% %7.1f%% %7.1f%%' % tuple(100.0 * sum(det[c][k] for c in CASE_NAMES) / max(1, tot) for k in (1, 2, 4))
    print(line)


def main(argv):
    iters = 120
    if '--iters' in argv:
        i = argv.index('--iters')
        iters = int(argv[i + 1])
        del argv[i:i + 2]
    th_v2 = VS.theta_from(argv[0])
    tr_pairs, ho_pairs, cur = [], [], None
    for a in argv[1:]:
        if a == '--train':
            cur = tr_pairs
        elif a == '--holdout':
            cur = ho_pairs
        else:
            cur.append(a)
    tr_pairs = list(zip(tr_pairs[::2], tr_pairs[1::2]))
    ho_pairs = list(zip(ho_pairs[::2], ho_pairs[1::2]))
    rng = random.Random(17)
    demos = [T.load_demo(c, e) for c, e in tr_pairs]
    S = T.scales_from(demos[0])
    pool = []
    for d in demos:
        pool += items_from(d, rng)
    rng.shuffle(pool)
    cut = int(len(pool) * 0.7)
    tr, va = pool[:cut], pool[cut:]
    ho = []
    for c, e in ho_pairs:
        ho += items_from(T.load_demo(c, e), rng)
    nf = lambda xs: sum(1 for x in xs if x['fake'])
    print('train shots %d (%d with fake) | validation shots %d (%d) | holdout-demo shots %d (%d)' % (
        len(tr), nf(tr), len(va), nf(va), len(ho), nf(ho)))
    print('objective (train, macro over fake cases): v2 params %.4f' % objective(th_v2, S, tr))
    print('\n--- SPSA from v2 params, %d iterations x 2 restarts ---' % iters)
    runs = [spsa(S, tr, th_v2, iters, sd) for sd in (5, 6)]
    th_new, jn = max(runs, key=lambda r: r[1])
    print('tuned objective (train): %.4f' % jn)
    names = T.PNAMES
    for i in list(range(9)) + [14, 15]:
        print('  %-10s %8.3f -> %8.3f' % (names[i], th_v2[i], th_new[i]))
    import json
    json.dump({'_note': 'SPSA on paired 60%% fake mix (va_tune2.py), shuffled 70/30 shot split',
               'nu': th_new[0], 'kappa': th_new[1], 'floor': th_new[2], 'wfb': th_new[3],
               'sigma_head': th_new[4], 'sigma_chest': th_new[5], 'sigma_feet': th_new[6],
               'logit_weight_head': th_new[7], 'logit_weight_chest': th_new[8], 'logit_weight_feet': 0.0,
               'logit_weight_generic': th_new[14], 'generic_radius': th_new[15]},
              open(r'C:\gitProjects\amalgam\ml\va_params_hitscan_v3.json', 'w'), indent=2)
    for title, ev in (('VALIDATION (random 30% of shots, thresholds from train shots)', va),
                      ('HOLDOUT DEMO (never seen in tuning)', ho)):
        if not ev:
            continue
        rows = []
        for tag, th in (('v2', th_v2), ('v3', th_new)):
            det, fa, _ = report(tag, th, S, tr, ev)
            rows.append((tag, det, fa))
        print_compare(title, ev, rows)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
