"""va_season.py - whole-season verdict per real player: evidence FOR and AGAINST silent aim, over all demos.

Per shot: calibrated log-LR (va_player.LRCal, fitted on TRAIN clean shots vs paired fakes).
  positive log-LR = evidence for (snap off a smooth trajectory onto a hit point)
  negative log-LR = evidence against (aim stayed on its trajectory, landed off the head, no snap, ...)
Per player over ALL his shots in ALL demos: G = max_pi sum log(1 - pi + pi*LR), pi_hat, and an empirical p-value
from clean sessions with the SAME number of shots (resampled whole lives from the train demos).

    python va_season.py params.json --train csv ev [...] --all csv ev [...]
"""
import bisect
import math
import random
import sys
from collections import defaultdict

import va_tune as T
import va_testmix as TM
import va_stress as VS
import va_risk as R
import va_player as PL


def player_shots(csv_path, ev_path, th, S_scales):
    d = T.load_demo(csv_path, ev_path)
    out = defaultdict(list)
    for s in TM.collect_shots(d):
        rec = T.record(d, s['a'], s['v'], s['t'], s['f'])
        if rec:
            out[s['a']].append((s['f'], s['kind'], T.llr_rec(rec, th, S_scales, 0)))
    return out


def null_G(lives, n_shots, cal, rng, reps=300):
    flat = None
    res = []
    for _ in range(reps):
        xs = []
        while len(xs) < n_shots:
            lf = rng.choice(lives)
            xs += [x0 for (_, x0, _) in lf]
        res.append(PL.G_of([cal(x) for x in xs[:n_shots]])[0])
    return sorted(res)


def main(argv):
    th = VS.theta_from(argv[0])
    tr, al, cur = [], [], None
    for x in argv[1:]:
        if x == '--train':
            cur = tr
        elif x == '--all':
            cur = al
        else:
            cur.append(x)
    tr = list(zip(tr[::2], tr[1::2]))
    al = list(zip(al[::2], al[1::2]))
    rng = random.Random(8)
    S_scales = T.scales_from(T.load_demo(*tr[0]))
    lives_tr = []
    for c, e in tr:
        lives_tr += R.demo_lives(c, e, th, S_scales, rng)
    cal = PL.LRCal([x0 for lf in lives_tr for (_, x0, _) in lf],
                   [x1 for lf in lives_tr for (_, _, x1) in lf if x1 is not None])
    season = defaultdict(list)
    demos_of = defaultdict(set)
    for c, e in al:
        tag = c.split('__')[-1][:5]
        for a, rows in player_shots(c, e, th, S_scales).items():
            season[a] += rows
            demos_of[a].add(tag)
    print('season view: %d players over %d demos' % (len(season), len(al)), flush=True)
    print('\n%-18s %-24s %5s %5s | %8s %8s | %6s %8s %8s | %s' % (
        'steamid64', 'demos', 'hits', 'miss', 'for', 'against', 'G', 'pi_hat', 'p-value', 'shots marked (post>0.5)'))
    rows = []
    for a, shots in season.items():
        if len(shots) < 30:
            continue
        lr = [cal(x) for _, _, x in shots]
        G, p = PL.G_of(lr)
        nul = null_G(lives_tr, len(shots), cal, random.Random(a % 100000))
        pv = (sum(1 for g in nul if g >= G) + 1) / (len(nul) + 1.0)
        marked = 0
        if p > 0:
            for l in lr:
                v = math.exp(min(30.0, l))
                marked += (p * v / (1 - p + p * v)) > 0.5
        rows.append((pv, a, shots, lr, G, p, marked))
    for pv, a, shots, lr, G, p, marked in sorted(rows, key=lambda r: (r[0], -r[4])):
        print('%-18d %-24s %5d %5d | %8.1f %8.1f | %6.2f %8.4f %8.3f | %d' % (
            a, ','.join(sorted(demos_of[a])), sum(1 for s in shots if s[1] == 'hit'), sum(1 for s in shots if s[1] == 'miss'),
            sum(l for l in lr if l > 0), sum(l for l in lr if l < 0), G, p, pv, marked))
    print('\n(p-value: share of clean sessions with the same shot count that score at least this G; '
          'with %d players, p ~ 1/%d is expected by chance for the most extreme one)' % (len(rows), len(rows)))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
