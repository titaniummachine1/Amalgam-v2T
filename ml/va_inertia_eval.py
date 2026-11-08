"""va_inertia_eval.py - does personal inertia help? Same paired 60%-fake test as va_tune2 (thresholds from the TRAIN
shots, evaluated on the shuffled 30% validation shots and on HOLDOUT demos), for GAMMA = 0 / 0.5 / 1.

    python va_inertia_eval.py params.json --train csv ev [...] --holdout csv ev [...]
"""
import random
import sys

import va_tune as T
import va_tune2 as T2
import va_stress as VS
import va_inertia as IN


def summary(tag, det, fa, cases):
    tot = sum(det[c][0] for c in cases)
    cl_n = fa['hit'][0] + fa['miss'][0]
    cells = []
    for k, lab in ((1, '0.1%'), (2, '0.3%'), (4, 'GH-matched')):
        caught = 100.0 * sum(det[c][k] for c in cases) / max(1, tot)
        fal = 100.0 * (fa['hit'][k] + fa['miss'][k]) / max(1, cl_n)
        cells.append('%s: caught %5.1f%% false %.2f%%' % (lab, caught, fal))
    hits = [c for c in cases if c.startswith('hit')]
    h = 100.0 * sum(det[c][2] for c in hits) / max(1, sum(det[c][0] for c in hits))
    m1 = det['miss: snap 1deg']
    m5 = det['miss: snap 5deg']
    return '  %-10s %s | hit fakes @0.3%%: %5.1f%% | 1deg snap %5.1f%% | 5deg snap %5.1f%%' % (
        tag, ' | '.join(cells), h, 100.0 * m1[2] / max(1, m1[0]), 100.0 * m5[2] / max(1, m5[0]))


def main(argv):
    th = VS.theta_from(argv[0])
    tr, ho, cur = [], [], None
    import va_llr as L
    print('trajectory model: %s, time-warp +-%g ticks' % (L.TRAJ, L.TWARP))
    if '--combat' in argv:
        T.SCALE_SOURCE = 'combat'
        IN.COMBAT = True
    basis = None
    for a in argv:
        if a.startswith('--emp='):
            basis = a.split('=', 1)[1]
    print('legit-noise and inertia reference: %s ticks; H0: %s' % (T.SCALE_SOURCE, ('empirical/' + basis) if basis else 'student-t'))
    for a in argv[1:]:
        if a.startswith('--traj=') or a.startswith('--amb=') or a.startswith('--twarp=') or a == '--combat' or a.startswith('--emp='):
            continue
        if a == '--train':
            cur = tr
        elif a == '--holdout':
            cur = ho
        else:
            cur.append(a)
    tr = list(zip(tr[::2], tr[1::2]))
    ho = list(zip(ho[::2], ho[1::2]))
    rng = random.Random(17)
    trd = [T.load_demo(c, e) for c, e in tr]
    hod = [T.load_demo(c, e) for c, e in ho]
    S = T.scales_from(trd[0])
    if basis:
        T.EMP_BASIS = basis
        T.EMP = T.emp_from(trd)
        T.H0_MODE = 'emp'
        print('empirical combat densities built for %d (speed bin, orientation) cells' % len(T.EMP))
    pop = IN.population(trd)
    print('population median |acceleration| (deg/tick^2) per regime: %s' % ', '.join('%d: %.3f' % kv for kv in sorted(pop.items())))
    allr = []
    for d in trd + hod:
        d.inertia = IN.ratios(d, pop)
        allr += list(d.inertia.values())
    allr.sort()
    print('personal inertia ratio over %d player-demos: p10=%.2f p50=%.2f p90=%.2f (1.0 = population)' % (
        len(allr), allr[len(allr) // 10], allr[len(allr) // 2], allr[int(len(allr) * .9)]))
    pool = []
    for d in trd:
        pool += T2.items_from(d, rng)
    rng.shuffle(pool)
    cut = int(len(pool) * 0.7)
    trn, val = pool[:cut], pool[cut:]
    hol = []
    for d in hod:
        hol += T2.items_from(d, rng)
    cases = T2.CASE_NAMES
    for title, ev in (('VALIDATION (random 30% of train-demo shots)', val), ('HOLDOUT demos', hol)):
        print('\n=== %s: %d shots ===' % (title, len(ev)))
        for g in (0.0, 0.5, 1.0):
            T.GAMMA = g
            det, fa, _ = T2.report('g=%.1f' % g, th, S, trn, ev)
            print(summary('gamma %.1f' % g, det, fa, cases))
    T.GAMMA = 0.0
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
