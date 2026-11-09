"""va_verdict_table.py - one line per (demo, player) from the Rust silent_aim verdicts.

    python va_verdict_table.py <root>\\verdicts [--all]     (default: only non-innocent players + per-demo summary)
"""
import glob
import json
import os
import sys


def main(argv):
    root = argv[0]
    show_all = '--all' in argv
    n_pd, counts, rows = 0, {}, []
    for p in sorted(glob.glob(os.path.join(root, '*', 'detections.json'))):
        demo = os.path.basename(os.path.dirname(p))
        try:
            j = json.load(open(p, encoding='utf-8-sig'))
        except Exception as e:
            print('bad json', demo, e)
            continue
        names = {}
        for d in j.get('detections', []):
            if d.get('algorithm') != 'silent_aim/verdict':
                continue
            x = d['data']
            pl = str(d.get('player') or x.get('player') or x.get('steamid') or '?')
            v = x.get('verdict', '?')
            n_pd += 1
            counts[v] = counts.get(v, 0) + 1
            rows.append((x.get('G_player_evidence', 0.0), demo, pl, v, x.get('shots'), x.get('hits'),
                         x.get('estimated_aimbot_share'), x.get('risk_percent_of_conviction')))
    rows.sort(reverse=True)
    print('%-48s %-18s %-34s %6s %5s %6s %7s %6s' % ('demo', 'player', 'verdict', 'shots', 'hits', 'G', 'pi_hat', 'risk%'))
    for G, demo, pl, v, n, h, pi, risk in rows:
        if show_all or not str(v).startswith('innocent'):
            print('%-48s %-18s %-34s %6s %5s %6.2f %7.4f %6.1f' % (demo[:48], pl, v, n, h, G, pi or 0, risk or 0))
    print('\n%d player-demos:' % n_pd, ', '.join('%s %d' % kv for kv in sorted(counts.items())))
    print('top G (innocent included):')
    for r in rows[:8]:
        print('   G %6.2f  %s  %s  %s  shots %s' % (r[0], r[1][:40], r[2], r[3], r[4]))


if __name__ == '__main__':
    main(sys.argv[1:])
