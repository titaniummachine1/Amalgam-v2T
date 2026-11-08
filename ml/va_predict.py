"""va_predict.py - classical (no network) view-angle predictor + evaluator.

Input : CSVs from demo-analysis `cli -a viewangles_to_csv` ->
        tick,name,steam_id,origin_x,origin_y,origin_z,viewangle,pitchangle,va_delta,pa_delta
        (viewangle = yaw, pitchangle = pitch, degrees).
Goal  : predict yaw/pitch H ticks ahead (H=6, 10; tick = 15 ms) from history only.

Predictors (all causal, only data at ticks <= t):
  hold   : angle(t)
  cv     : constant angular velocity from last K ticks
  damped : velocity decays by factor g per tick (fit K, g)
  lock   : damped extrapolation + pull toward the bearing of the nearest enemy
           (enemy position extrapolated H ticks by constant velocity), gated on
           how far the aim already is from the enemy and how fast it is moving.

Everything is stdlib so it runs on the bare msys64 python. Fit on the first
half of the demos, report on the held-out second half. Usage:
    python va_predict.py out1.csv [out2.csv ...] [--stride 3]
"""
import csv
import math
import sys
from collections import defaultdict

DT = 0.015
HORIZONS = (4, 5, 6, 10)
MAXK = 12


def wrap(a):
    """Wrap to [-180, 180)."""
    return (a + 180.0) % 360.0 - 180.0


def load(path):
    """-> {tick: {steam_id: (x, y, yaw, pitch)}}"""
    by_tick = defaultdict(dict)
    with open(path, newline='', encoding='utf-8') as f:
        for r in csv.DictReader(f):
            try:
                by_tick[int(r['tick'])][r['steam_id']] = (
                    float(r['origin_x']), float(r['origin_y']),
                    float(r['viewangle']), float(r['pitchangle']),
                    float(r.get('origin_z') or 0.0))
            except (ValueError, KeyError):
                continue
    return by_tick


def segments(by_tick):
    """Continuous runs per player: sid -> list of runs, run = [(tick, x, y, yaw, pitch)].
    Yaw is unwrapped inside a run. A run breaks on any tick gap."""
    runs = defaultdict(list)
    cur = {}
    for t in sorted(by_tick):
        seen = by_tick[t]
        for sid in list(cur):
            if sid not in seen or cur[sid][-1][0] != t - 1:
                runs[sid].append(cur.pop(sid))
        for sid, (x, y, yaw, pit, z) in seen.items():
            run = cur.setdefault(sid, [])
            if run:
                yaw = run[-1][3] + wrap(yaw - run[-1][3])
            run.append((t, x, y, yaw, pit, z))
    for sid, run in cur.items():
        runs[sid].append(run)
    return runs


def build_samples(by_tick, stride=1, hmax=max(HORIZONS)):
    """One sample per (player, tick) with MAXK ticks of history and hmax of future.
    sample = dict(hist_yaw, hist_pit, own xy, enemy xy at t, enemy vel, truth[H])"""
    runs = segments(by_tick)
    out = []
    for sid, rl in runs.items():
        for run in rl:
            n = len(run)
            for i in range(MAXK, n - hmax, stride):
                t = run[i][0]
                # nearest other player at tick t
                me = run[i]
                best, bd = None, 1e18
                for osid, o in by_tick[t].items():
                    if osid == sid:
                        continue
                    d = (o[0] - me[1]) ** 2 + (o[1] - me[2]) ** 2
                    if d < bd:
                        best, bd = osid, d
                if best is None or bd > 3000.0 ** 2:
                    continue
                e0 = by_tick[t][best]
                e1 = by_tick[t - 4].get(best) if (t - 4) in by_tick else None
                if e1 is None:
                    continue
                ev = ((e0[0] - e1[0]) / 4.0, (e0[1] - e1[1]) / 4.0)
                hy = [run[i - k][3] for k in range(MAXK, -1, -1)]   # oldest..now
                hp = [run[i - k][4] for k in range(MAXK, -1, -1)]
                s = {
                    'hy': hy, 'hp': hp, 'x': me[1], 'y': me[2], 'z': me[5],
                    'ex': e0[0], 'ey': e0[1], 'ez': e0[4], 'evx': ev[0], 'evy': ev[1],
                    'ty': {H: run[i + H][3] for H in HORIZONS},
                    'tp': {H: run[i + H][4] for H in HORIZONS},
                }
                out.append(s)
    return out


def vel(h, K):
    return (h[-1] - h[-1 - K]) / K


def pred_hold(s, H, key):
    return s[key][-1]


def pred_cv(s, H, key, K=3):
    h = s[key]
    return h[-1] + vel(h, K) * H


def pred_damped(s, H, key, K=3, g=0.9):
    h = s[key]
    v = vel(h, K)
    tot = g * (1.0 - g ** H) / (1.0 - g) if g < 1.0 else H
    return h[-1] + v * tot


def bearing(s, H):
    """Yaw/pitch-free bearing from player to enemy extrapolated H ticks (yaw only)."""
    ex = s['ex'] + s['evx'] * H
    ey = s['ey'] + s['evy'] * H
    return math.degrees(math.atan2(ey - s['y'], ex - s['x']))


def pred_lock_yaw(s, H, K=3, g=0.9, gate=25.0, pull=0.5, vmax=3.0):
    """Damped extrapolation, then pull a fraction toward the enemy bearing when
    the aim is already within `gate` degrees of it and not flicking (|v| < vmax deg/tick)."""
    h = s['hy']
    base = pred_damped(s, H, 'hy', K, g)
    b = bearing(s, H)
    err = wrap(b - base)
    v = abs(vel(h, K))
    if abs(wrap(b - h[-1])) <= gate and v < vmax:
        return base + pull * err
    return base


PMAX = 89.0   # engine pitch clamp


def clampp(p):
    return max(-PMAX, min(PMAX, p))


def pitch_target(s, H):
    """Pitch (Source: +down) toward the enemy's origin height; pull is fitted, so a
    constant offset (chest vs origin) is absorbed by pitch_off."""
    ex = s['ex'] + s['evx'] * H
    ey = s['ey'] + s['evy'] * H
    d = math.hypot(ex - s['x'], ey - s['y'])
    return math.degrees(math.atan2(-(s['ez'] - s['z']), max(d, 1.0)))


def pred_lock_pitch(s, H, K=3, g=0.9, gate=20.0, pull=0.5, vmax=2.0):
    base = pred_damped(s, H, 'hp', K, g)
    t = pitch_target(s, H)
    if abs(t - s['hp'][-1]) <= gate and abs(vel(s['hp'], K)) < vmax:
        base += pull * (t - base)
    return clampp(base)


def gc_err(y1, p1, y2, p2):
    """Great-circle angle (deg) between two view directions; yaw error shrinks by
    cos(pitch) near the poles, which is the real on-screen miss distance."""
    a1, b1, a2, b2 = map(math.radians, (y1, p1, y2, p2))
    c = math.sin(b1) * math.sin(b2) + math.cos(b1) * math.cos(b2) * math.cos(a1 - a2)
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))


def errs(samples, fn_yaw, fn_pit, H):
    ey, ep = [], []
    for s in samples:
        ey.append(abs(wrap(fn_yaw(s, H) - s['ty'][H])))
        ep.append(abs(clampp(fn_pit(s, H)) - s['tp'][H]))
    return ey, ep


def errs_gc(samples, fn_yaw, fn_pit, H):
    return [gc_err(fn_yaw(s, H), clampp(fn_pit(s, H)), s['ty'][H], s['tp'][H]) for s in samples]


def zone(s):
    a = abs(s['hp'][-1])
    return 'pitch<30' if a < 30 else ('pitch30-60' if a < 60 else 'pitch>=60')


def stats(v):
    if not v:
        return 'n=0'
    v = sorted(v)
    n = len(v)
    return 'n=%d mean=%.2f med=%.2f p90=%.2f <=5deg=%.1f%%' % (
        n, sum(v) / n, v[n // 2], v[int(n * 0.9)], 100.0 * sum(1 for x in v if x <= 5.0) / n)


def fit(train):
    """Small grid search on the TRAIN half, objective = mean abs yaw+pitch error at all H."""
    best = None
    for K in (2, 3, 4, 6):
        for g in (0.7, 0.8, 0.88, 0.94, 0.98):
            tot = 0.0
            for H in HORIZONS:
                ey, ep = errs(train, lambda s, h: pred_damped(s, h, 'hy', K, g),
                              lambda s, h: pred_damped(s, h, 'hp', K, g), H)
                tot += sum(ey) / len(ey) + sum(ep) / len(ep)
            if best is None or tot < best[0]:
                best = (tot, K, g)
    _, K, g = best
    bestl = None
    for gate in (10.0, 25.0, 45.0):
        for pull in (0.2, 0.4, 0.6, 0.8):
            for vmax in (1.0, 3.0, 6.0):
                tot = 0.0
                for H in HORIZONS:
                    ey, _ = errs(train, lambda s, h: pred_lock_yaw(s, h, K, g, gate, pull, vmax),
                                 lambda s, h: 0.0, H)
                    tot += sum(ey) / len(ey)
                if bestl is None or tot < bestl[0]:
                    bestl = (tot, gate, pull, vmax)
    bestp = None
    for gate in (10.0, 20.0, 40.0):
        for pull in (0.0, 0.2, 0.4, 0.6):      # 0.0 = "don't lock pitch" is allowed
            for vmax in (0.5, 1.5, 3.0):
                tot = 0.0
                for H in HORIZONS:
                    _, ep = errs(train, lambda s, h: 0.0,
                                 lambda s, h: pred_lock_pitch(s, h, K, g, gate, pull, vmax), H)
                    tot += sum(ep) / len(ep)
                if bestp is None or tot < bestp[0]:
                    bestp = (tot, gate, pull, vmax)
    return K, g, bestl[1:], bestp[1:]


def main(argv):
    stride = 3
    files = []
    i = 0
    while i < len(argv):
        if argv[i] == '--stride':
            stride = int(argv[i + 1])
            i += 2
        else:
            import glob
            files.extend(sorted(glob.glob(argv[i])) or [argv[i]])   # cmd/PowerShell don't expand *
            i += 1
    if not files:
        print('usage: va_predict.py out1.csv [out2.csv ...] [--stride N]')
        return 1
    if len(files) == 1:
        # single demo: fit on the first half of the ticks, test on the second half
        bt = load(files[0])
        ticks = sorted(bt)
        mid = ticks[len(ticks) // 2]
        a = {t: v for t, v in bt.items() if t < mid}
        b = {t: v for t, v in bt.items() if t >= mid}
        per = [build_samples(a, stride), build_samples(b, stride)]
    else:
        per = [build_samples(load(f), stride) for f in files]
    half = max(1, len(per) // 2)
    train = [s for p in per[:half] for s in p]
    test = [s for p in per[half:] for s in p]
    print('train samples=%d (files %d)  test samples=%d (files %d)' %
          (len(train), half, len(test), len(per) - half))
    K, g, (gate, pull, vmax), (pgate, ppull, pvmax) = fit(train)
    print('fit: K=%d g=%.2f yaw-lock gate=%.0f pull=%.1f vmax=%.1f | pitch-lock gate=%.0f pull=%.1f vmax=%.1f'
          % (K, g, gate, pull, vmax, pgate, ppull, pvmax))
    for H in HORIZONS:
        print('\n== H=%d ticks (%.0f ms)  held-out ==' % (H, H * DT * 1000))
        rows = [
            ('hold', lambda s, h: pred_hold(s, h, 'hy'), lambda s, h: pred_hold(s, h, 'hp')),
            ('cv', lambda s, h: pred_cv(s, h, 'hy'), lambda s, h: pred_cv(s, h, 'hp')),
            ('damped', lambda s, h: pred_damped(s, h, 'hy', K, g), lambda s, h: pred_damped(s, h, 'hp', K, g)),
            ('lock', lambda s, h: pred_lock_yaw(s, h, K, g, gate, pull, vmax),
             lambda s, h: pred_lock_pitch(s, h, K, g, pgate, ppull, pvmax)),
        ]
        for name, fy, fp in rows:
            ey, ep = errs(test, fy, fp, H)
            print('%-7s yaw   %s' % (name, stats(ey)))
            print('%-7s pitch %s' % ('', stats(ep)))
        # great-circle (true on-screen) error, by method, and by |pitch| zone
        lp = lambda s, h: pred_lock_pitch(s, h, K, g, pgate, ppull, pvmax)
        ly = lambda s, h: pred_lock_yaw(s, h, K, g, gate, pull, vmax)
        dy = lambda s, h: pred_damped(s, h, 'hy', K, g)
        dp = lambda s, h: pred_damped(s, h, 'hp', K, g)
        hy = lambda s, h: pred_hold(s, h, 'hy')
        hp = lambda s, h: pred_hold(s, h, 'hp')
        print('great-circle error (deg):')
        for name, fy, fp in (('hold', hy, hp), ('damped', dy, dp), ('lock', ly, lp)):
            print('  %-7s all  %s' % (name, stats(errs_gc(test, fy, fp, H))))
        for z in ('pitch<30', 'pitch30-60', 'pitch>=60'):
            sub = [s for s in test if zone(s) == z]
            if sub:
                print('  [%s] hold %s' % (z, stats(errs_gc(sub, hy, hp, H))))
                print('  [%s] lock %s' % (z, stats(errs_gc(sub, ly, lp, H))))
                # does the best damping differ by zone? (user hypothesis: aim is
                # harder / different near straight up-down)
                trn = [s for s in train if zone(s) == z]
                if len(trn) > 200:
                    bg = min(((sum(errs_gc(trn, lambda s, h, g_=g_: pred_damped(s, h, 'hy', K, g_),
                                           lambda s, h, g_=g_: pred_damped(s, h, 'hp', K, g_), H)), g_)
                              for g_ in (0.7, 0.8, 0.88, 0.94, 0.98)))[1]
                    print('  [%s] best damping g=%.2f (n_train=%d)' % (z, bg, len(trn)))
        # split by current angular speed: tracking (slow) vs flicking (fast)
        slow = [s for s in test if abs(vel(s['hy'], 3)) < 1.0]
        fast = [s for s in test if abs(vel(s['hy'], 3)) >= 1.0]
        for tag, sub in (('slow(<1deg/tick)', slow), ('fast(>=1deg/tick)', fast)):
            if sub:
                ey, _ = errs(sub, lambda s, h: pred_lock_yaw(s, h, K, g, gate, pull, vmax),
                             lambda s, h: 0.0, H)
                eh, _ = errs(sub, lambda s, h: pred_hold(s, h, 'hy'), lambda s, h: 0.0, H)
                print('lock yaw %-18s %s | hold %s' % (tag, stats(ey), stats(eh)))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
