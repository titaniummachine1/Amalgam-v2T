"""va_risk.py - per-player accumulated silent-aim risk (CUSUM-style evidence with decay), in the spirit of
titaniummachine1/Cheater_Detection's Evidence_system (per-shot gain cap, clean-shot penalty, decay, threshold),
but on the per-shot log-likelihood ratio from the stacked detector (va_tune / va_params_hitscan_v3.json).

  per shot      g = clip(LLR, LO, HI) - K          (clean shots are negative -> "keeps using it more than not")
  between shots S *= exp(-dt / TAU)                 (idle decay, seconds)
  on respawn    S *= DEATH_KEEP                     (decay after death)
  accumulate    S = max(0, S + g);  alarm when S >= H, risk% = 100 * min(1, S / H) (suspicious >= 30)

H is calibrated so bootstrapped CLEAN play (whole lives resampled from the clean demos) alarms at most once per
100 hours. Cheaters are simulated on the same real lives: on each shot, with probability q, the shot's paired fake
(head/chest/sloppy/linger snaps on hits, 1/5/10/20 deg snaps on misses) replaces the real one.

    python va_risk.py params.json --train csv ev [...] --test csv ev [...]
"""
import bisect
import csv
import math
import random
import sys
from collections import defaultdict

import va_tune as T
import va_testmix as TM
import va_stress as VS
import va_tune2 as T2

TPS = 66.67


def spawns_of(ev_path):
    sp = defaultdict(list)
    with open(ev_path, newline='') as f:
        for r in csv.DictReader(f):
            if r['kind'] == 'spawn' and int(r['actor']):
                sp[int(r['actor'])].append(int(r['tick']))
    for a in sp:
        sp[a].sort()
    return sp


INERTIA_POP = None      # set to va_inertia.population(...) to give every loaded demo personal inertia ratios


def demo_lives(csv_path, ev_path, th, S_scales, rng):
    """-> list of lives; life = list of (tick, x_clean, x_fake_or_None)."""
    d = T.load_demo(csv_path, ev_path)
    if INERTIA_POP is not None:
        import va_inertia as IN
        d.inertia = IN.ratios(d, INERTIA_POP)
    sp = spawns_of(ev_path)
    per = defaultdict(list)
    for s in TM.collect_shots(d):
        sd = d.ser[s['a']]
        rec0 = T.record(d, s['a'], s['v'], s['t'], s['f'])
        if not rec0:
            continue
        x0 = T.llr_rec(rec0, th, S_scales, 0)
        x1 = None
        case = T2.pick(rng, s['kind'])
        ov = TM.make_overrides(d, s, case, rng)
        if ov and all(v is not None for v in ov.values()) and all(k in sd for k in ov):
            old = {k: sd[k] for k in ov}
            for k, val in ov.items():
                sd[k] = val
            rec1 = T.record(d, s['a'], s['v'], s['t'], s['f'])
            for k, val in old.items():
                sd[k] = val
            if rec1:
                x1 = T.llr_rec(rec1, th, S_scales, 0)
        per[s['a']].append((s['f'], x0, x1))
    lives = []
    for a, rows in per.items():
        rows.sort()
        spa = sp.get(a, [])
        cur, idx = [], None
        for r in rows:
            li = bisect.bisect_right(spa, r[0])
            if idx is not None and li != idx and cur:
                lives.append(cur)
                cur = []
            idx = li
            cur.append(r)
        if cur:
            lives.append(cur)
    return lives


def session(lives, hours, rng):
    """Concatenate random whole lives until `hours` of play -> list of lives (each list of (dt_s, x0, x1))."""
    out, total = [], 0.0
    while total < hours * 3600:
        lf = rng.choice(lives)
        seq, prev = [], None
        for (t, x0, x1) in lf:
            dt = 0.0 if prev is None else (t - prev) / TPS
            prev = t
            seq.append((dt, x0, x1))
            total += dt
        total += 5.0                    # respawn gap
        out.append(seq)
    return out


def run(sess, P, q=0.0, rng=None, stop_at_alarm=False):
    """-> (alarms, t_first_alarm_s or None, shots_to_alarm or None)."""
    K, LO, HI, KEEP, TAU, H = P
    Sv, alarms, t, n, first = 0.0, 0, 0.0, 0, None
    for li, life in enumerate(sess):
        if li:
            Sv *= KEEP
            t += 5.0
        for (dt, x0, x1) in life:
            t += dt
            n += 1
            if TAU:
                Sv *= math.exp(-dt / TAU)
            x = x1 if (q > 0 and x1 is not None and rng.random() < q) else x0
            Sv = max(0.0, Sv + min(HI, max(LO, x)) - K)
            if Sv >= H:
                alarms += 1
                if first is None:
                    first = (t, n)
                if stop_at_alarm:
                    return alarms, first
                Sv = 0.0
    return alarms, first


def calibrate_H(legit_sessions, P_wo_H, target_per_100h, hours_total):
    allowed = target_per_100h * hours_total / 100.0
    lo, hi = 1.0, 2000.0
    for _ in range(14):
        mid = math.sqrt(lo * hi)
        al = sum(run(s, P_wo_H + (mid,))[0] for s in legit_sessions)
        if al > allowed:
            lo = mid
        else:
            hi = mid
    return hi


def detect_stats(lives, P, q, rng, n_sess=200, hours=1.0):
    ts = []
    for _ in range(n_sess):
        s = session(lives, hours, rng)
        al, first = run(s, P, q, rng, stop_at_alarm=True)
        ts.append(first[0] / 60.0 if first else None)
    hit = [x for x in ts if x is not None]
    pr = lambda m: 100.0 * sum(1 for x in hit if x <= m) / len(ts)
    med = sorted(hit)[len(hit) // 2] if hit else float('nan')
    return pr(15), pr(30), pr(60), med


def main(argv):
    th = VS.theta_from(argv[0])
    tr, te, cur = [], [], None
    for x in argv[1:]:
        if x == '--train':
            cur = tr
        elif x == '--test':
            cur = te
        else:
            cur.append(x)
    tr = list(zip(tr[::2], tr[1::2]))
    te = list(zip(te[::2], te[1::2]))
    rng = random.Random(9)
    S_scales = T.scales_from(T.load_demo(*tr[0]))
    lives_tr, lives_te = [], []
    for c, e in tr:
        lives_tr += demo_lives(c, e, th, S_scales, rng)
    for c, e in te:
        lives_te += demo_lives(c, e, th, S_scales, rng)
    shots = lambda L: sum(len(x) for x in L)
    print('train lives %d (%d shots) | test lives %d (%d shots)' % (len(lives_tr), shots(lives_tr), len(lives_te), shots(lives_te)))

    LEGIT_H = 100.0
    legit_tr = [session(lives_tr, 10.0, random.Random(100 + i)) for i in range(int(LEGIT_H / 10))]
    best = None
    print('\ngrid (thresholds H calibrated to <= 1 clean alarm / 100 h on bootstrapped train play):')
    print('  K    HI   KEEP  TAU(s)   H      | detect within 60 min at q=10%% / 25%%')
    for K in (0.5, 1.5, 3.0):
        for HI in (8.0, 15.0):
            for KEEP in (0.6, 1.0):
                for TAU in (900.0, 0.0):
                    base = (K, -3.0, HI, KEEP, TAU)
                    H = calibrate_H(legit_tr, base, 1.0, LEGIT_H)
                    P = base + (H,)
                    d10 = detect_stats(lives_tr, P, 0.10, random.Random(5), n_sess=80)[2]
                    d25 = detect_stats(lives_tr, P, 0.25, random.Random(6), n_sess=80)[2]
                    print('  %.1f  %4.0f  %.1f  %6s  %7.1f | %5.1f%% / %5.1f%%' % (K, HI, KEEP, int(TAU) or 'none', H, d10, d25))
                    key = (d10, d25)
                    if best is None or key > best[0]:
                        best = (key, P)
    P = best[1]
    print('\nchosen: K=%.1f LO=%.1f HI=%.1f DEATH_KEEP=%.1f TAU=%s s  H=%.1f' % (P[0], P[1], P[2], P[3], int(P[4]) or 'none', P[5]))

    # ---- holdout evaluation
    legit_te = [session(lives_te, 10.0, random.Random(900 + i)) for i in range(20)]
    fa = sum(run(s, P)[0] for s in legit_te)
    print('\nHOLDOUT clean play, bootstrapped 200 h: %d alarms -> %.2f per 100 h' % (fa, fa / 2.0))
    print('HOLDOUT cheater sessions (1 h each, real lives, aimbot used on a share q of shots):')
    print('  q     flagged by 15 / 30 / 60 min    median time to flag')
    for q in (0.02, 0.05, 0.10, 0.25, 0.50, 1.00):
        a15, a30, a60, med = detect_stats(lives_te, P, q, random.Random(int(q * 1000)), n_sess=200)
        print('  %3.0f%%  %5.1f%% / %5.1f%% / %5.1f%%        %5.1f min' % (100 * q, a15, a30, a60, med))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
