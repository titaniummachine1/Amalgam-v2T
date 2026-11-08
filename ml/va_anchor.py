"""va_anchor.py - which tick carries a silent aim? Lag between the attacker's last shot and the damage.

A silent aimbot overrides the angle on the tick the weapon FIRES. For hitscan that equals the damage
tick, for projectiles (rockets, pipes) the damage comes later. This prints, per weapon id, how many
ticks sit between the last fire event and the hurt event, plus how many hits are 'instant'.

    python va_anchor.py events.csv [events2.csv ...]
"""
import bisect
import csv
import sys
from collections import defaultdict


def main(paths):
    lag = defaultdict(list)
    for p in paths:
        fires, hurts = defaultdict(list), []
        with open(p, newline='') as f:
            for r in csv.DictReader(f):
                t, a = int(r['tick']), int(r['actor'])
                if r['kind'] == 'fire':
                    fires[a].append(t)
                elif r['kind'] == 'hurt' and a and a != int(r['target']):
                    hurts.append((t, a, int(r['extra'])))
        for a in fires:
            fires[a].sort()
        for t, a, w in hurts:
            fs = fires.get(a)
            if not fs:
                continue
            i = bisect.bisect_right(fs, t) - 1
            if i >= 0 and t - fs[i] <= 90:
                lag[w].append(t - fs[i])
    print('%-10s %6s %8s %8s %8s %10s' % ('weapon_id', 'hits', 'lag p10', 'lag p50', 'lag p90', 'lag<=1 tick'))
    tot = inst = 0
    for w, v in sorted(lag.items(), key=lambda kv: -len(kv[1])):
        v.sort()
        n = len(v)
        i1 = sum(1 for x in v if x <= 1)
        tot += n
        inst += i1
        print('%-10d %6d %8d %8d %8d %9.0f%%' % (w, n, v[int(n * .1)], v[n // 2], v[int(n * .9)], 100.0 * i1 / n))
    print('overall: %d hits, %.0f%% land within 1 tick of the last shot (hitscan-like)' % (tot, 100.0 * inst / max(1, tot)))


if __name__ == '__main__':
    main(sys.argv[1:])
