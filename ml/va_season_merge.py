"""va_season_merge.py - join a player's shots across demos (sessions) into one season verdict.

Input: the per-shot dumps the Rust `silent_aim` algorithm writes when SILENT_AIM_DUMP=1
(output/silent_aim_shots.csv: player,tick,kind,victim,raw_llr,log_lr), one per demo, plus the frozen model JSON.
Same judge as in the GUI: G = max_pi sum log(1 - pi + pi*LR), thresholds from the model (shot-count bins).

    python va_season_merge.py silent_aim_model.json dump1.csv [dump2.csv ...]
"""
import csv
import json
import math
import sys
from collections import defaultdict

MISS_WEIGHT = 0.0   # same as the GUI parameter miss_evidence_weight (harm principle)


def thresholds(model, n):
    v = model['verdict']
    x = math.log(max(1, n))
    if x <= math.log(v[0]['shots']):
        return v[0]['suspicious_G'], v[0]['cheater_G']
    for a, b in zip(v, v[1:]):
        x0, x1 = math.log(a['shots']), math.log(b['shots'])
        if x <= x1:
            f = (x - x0) / (x1 - x0)
            return (a['suspicious_G'] + f * (b['suspicious_G'] - a['suspicious_G']),
                    a['cheater_G'] + f * (b['cheater_G'] - a['cheater_G']))
    return v[-1]['suspicious_G'], v[-1]['cheater_G']


def main(argv):
    model = json.load(open(argv[0]))
    per = defaultdict(list)
    demos = defaultdict(set)
    for p in argv[1:]:
        parts = p.replace('\\', '/').split('/')
        tag = parts[-3] if len(parts) >= 3 and parts[-2] == 'output' else parts[-2]   # <demo>/output/silent_aim_shots.csv
        for r in csv.DictReader(open(p)):
            l = float(r['log_lr'])
            if r['kind'] == 'miss' and l > 0:
                l *= MISS_WEIGHT          # harm principle: a shot that damaged nobody cannot prosecute
            per[r['player']].append(l)
            demos[r['player']].add(tag)
    print('%-18s %6s %5s | %-34s %6s %6s %8s %8s %9s' % ('player', 'demos', 'shots', 'season verdict', 'risk%', 'G', 'pi_hat', 'for', 'against'))
    rows = []
    for a, lrs in per.items():
        if len(lrs) < 30:
            continue
        ex = [math.exp(min(30.0, l)) for l in lrs]
        G, pi = 0.0, 0.0
        for p in model['pi_grid']:
            s = sum(math.log(1 - p + p * v) for v in ex)
            if s > G:
                G, pi = s, p
        sus, che = thresholds(model, len(lrs))
        verdict = 'CHEATER (beyond reasonable doubt)' if G >= che else ('suspicious (insufficient proof)' if G >= sus else 'innocent')
        rows.append((G, a, len(demos[a]), len(lrs), verdict, min(100.0, 100 * G / che), pi,
                     sum(l for l in lrs if l > 0), sum(l for l in lrs if l < 0)))
    for G, a, nd, n, verdict, risk, pi, f, ag in sorted(rows, reverse=True):
        print('%-18s %6d %5d | %-34s %6.1f %6.2f %8.4f %8.1f %9.1f' % (a, nd, n, verdict, risk, G, pi, f, ag))
    print('\n%d players; %d innocent, %d suspicious, %d convicted' % (
        len(rows), sum(1 for r in rows if r[4] == 'innocent'), sum(1 for r in rows if r[4].startswith('susp')),
        sum(1 for r in rows if r[4].startswith('CHEATER'))))


if __name__ == '__main__':
    main(sys.argv[1:])
