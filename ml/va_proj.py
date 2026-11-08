"""va_proj.py - perfect-silent check for projectiles: reconstruct the view angle that LAUNCHED each projectile
(from its spawn velocity, using the game's / Amalgam's fire setup) and compare it with the view angle the demo
recorded for the owner on that tick. A legit shot matches to within quantisation; a (perfect) silent shot does not,
even when the recorded angle never snaps.

Fire setup (Amalgam SDK::GetProjectileFireSetup / ProjectileSimulation.cpp, mirrors TF2):
  rocket   src = eye + f*23.5 + r*Y + u*Z  (Y = 12, -12 if cl_flipviewmodels, 0 centerfire; Z = -3, +8 ducked)
           direction = normalize(eye + f*2000 - src)       (shortened to the wall hit if the trace stops early)
  pipe     src = eye + f*16 + r*8 + u*-6, velocity = f*speed + u*200 (+ up to +-10 random right/up)

Input: dataset/projectiles/<demo>.csv (demo-analysis `projectiles_to_csv`) + dataset/csv/<demo>.csv (view angles).
    python va_proj.py <demo-basename> [...]
"""
import csv
import math
import re
import sys
from collections import defaultdict

import va_predict as vp
import va_silent as vs

ROOT = r'C:\gitProjects\amalgam\dataset'
EYE = {'Scout': 65.0, 'Soldier': 68.0, 'Pyro': 68.0, 'Demoman': 68.0, 'Engineer': 68.0,
       'Heavy': 75.0, 'HeavyWeapons': 75.0, 'Medic': 75.0, 'Sniper': 75.0, 'Spy': 75.0}
FL_DUCKING = 1 << 1
D_GRID = [200.0 * (10 ** (i / 39.0)) for i in range(40)]      # 200 .. 2000 units, log-spaced
SIM = '--sim' in sys.argv
SIM_STRIDE = 2
SIM_DEG = (1.0, 2.0, 3.0, 5.0, 10.0)
VEC = re.compile(r'\(([-\d.e]+); ([-\d.e]+); ([-\d.e]+)\)')


def vecs(yaw, pitch):
    cy, sy = math.cos(math.radians(yaw)), math.sin(math.radians(yaw))
    cp, sp = math.cos(math.radians(pitch)), math.sin(math.radians(pitch))
    f = (cp * cy, cp * sy, -sp)
    r = (sy, -cy, 0.0)                      # Source AngleVectors with roll 0
    u = (sp * cy, sp * sy, cp)
    return f, r, u


def ang_of(d):
    x, y, z = d
    return math.degrees(math.atan2(y, x)), math.degrees(math.atan2(-z, math.hypot(x, y)))


def norm(d):
    n = math.sqrt(d[0] ** 2 + d[1] ** 2 + d[2] ** 2) or 1.0
    return (d[0] / n, d[1] / n, d[2] / n)


def rocket_dir(eye, yaw, pitch, Y, Z, forward=2000.0):
    f, r, u = vecs(yaw, pitch)
    src = tuple(eye[i] + f[i] * 23.5 + r[i] * Y + u[i] * Z for i in range(3))
    end = tuple(eye[i] + f[i] * forward for i in range(3))
    return norm(tuple(end[i] - src[i] for i in range(3)))


def invert(target_ang, pred, start):
    """Find view angles whose predicted launch direction has angles target_ang (fixed-point iteration)."""
    y, p = start
    for _ in range(12):
        py, pp = ang_of(pred(y, p))
        dy, dp = vp.wrap(target_ang[0] - py), target_ang[1] - pp
        y, p = y + dy, max(-89.9, min(89.9, p + dp))
        if abs(dy) < 1e-5 and abs(dp) < 1e-5:
            break
    return y, p


def parse(path):
    rows = []
    with open(path, newline='', encoding='utf-8') as f:
        rd = csv.reader(f)
        next(rd)
        for r in rd:
            if len(r) < 6:
                continue
            tick, ent, cls = int(r[0]), int(r[1]), r[2]
            removed = int(r[3]) if r[3] else None
            views, props = r[4], ','.join(r[5:])
            pv = {}
            for kv in props.split(' | '):
                if '=' in kv:
                    k, v = kv.split('=', 1)
                    pv[k.strip()] = v.strip()
            vw = {}
            for item in views.split(' '):
                if ':' not in item:
                    continue
                e, rest = item.split(':', 1)
                parts = rest.split(';')
                if len(parts) >= 8:
                    vw[int(e)] = (int(parts[0]), float(parts[1]), float(parts[2]),
                                  (float(parts[3]), float(parts[4]), float(parts[5])), parts[6], int(parts[7]))
            pv['_removed'] = removed
            rows.append((tick, ent, cls, vw, pv))
    return rows


# ---------------------------------------------------------------- map from rocket impacts
CELL = 32.0


def impact_point(pv, tick):
    """Where a rocket exploded: straight flight from its spawn origin until the entity was deleted."""
    vel = vec_of(pv, 'DT_TFBaseRocket.m_vInitialVelocity')
    org0 = vec_of(pv, 'DT_TFBaseRocket.m_vecOrigin')
    rm = pv.get('_removed')
    if vel is None or org0 is None or rm is None or rm <= tick:
        return None
    dt = (rm - tick - 0.5) / 66.67
    return (org0[0] + vel[0] * dt, org0[1] + vel[1] * dt, org0[2] + vel[2] * dt)


def build_impact_grid(bases):
    """World-surface samples = rocket impacts not on a player, pooled over all demos of the map."""
    import va_silent2 as v2
    grid = defaultdict(list)
    n = 0
    for base in bases:
        rows = parse(r'%s\projectiles\%s.csv' % (ROOT, base))
        pos = v2.load_pos(r'%s\csv\%s.csv' % (ROOT, base))
        for tick, ent, cls, vw, pv in rows:
            if cls != 'CTFProjectile_Rocket':
                continue
            E = impact_point(pv, tick)
            if E is None or (pv['_removed'] - tick) < 3:
                continue
            rm = pv['_removed']
            on_player = False
            for sid, pm in pos.items():
                q = pm.get(rm) or pm.get(rm - 1)
                if q and abs(q[0] - E[0]) < 40 and abs(q[1] - E[1]) < 40 and -10 < E[2] - q[2] < 95:
                    on_player = True
                    break
            if on_player:
                continue
            grid[(int(E[0] // CELL), int(E[1] // CELL), int(E[2] // CELL))].append(E)
            n += 1
    return grid, n


def near_surface(grid, P, r=20.0):
    cx, cy, cz = int(P[0] // CELL), int(P[1] // CELL), int(P[2] // CELL)
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            for dz in (-1, 0, 1):
                for q in grid.get((cx + dx, cy + dy, cz + dz), ()):
                    if (q[0] - P[0]) ** 2 + (q[1] - P[1]) ** 2 + (q[2] - P[2]) ** 2 < r * r:
                        return True
    return False


def trace_view(grid, pos, eye, yaw, pitch, tick, shooter):
    """Distance at which the recorded view ray first meets a sampled world surface or another player's body,
    or None if nothing sampled is met before 2000 units (unknown)."""
    f, _, _ = vecs(yaw, pitch)
    bodies = []
    for sid, pm in pos.items():
        if sid == shooter:
            continue
        q = pm.get(tick)
        if q:
            bodies.append(q)
    D = 16.0
    while D <= 2000.0:
        P = (eye[0] + f[0] * D, eye[1] + f[1] * D, eye[2] + f[2] * D)
        for q in bodies:
            if abs(q[0] - P[0]) < 24 and abs(q[1] - P[1]) < 24 and 0 <= P[2] - q[2] <= 82:
                return D
        if near_surface(grid, P, TRACE_R):
            return D
        D += TRACE_STEP
    return None


TRACE_R = 8.0          # a grazing ray must not 'hit' floor samples it only passes over
TRACE_STEP = 4.0
BAND = 0.25            # +- relative tolerance on the traced convergence distance


def vec_of(pv, *keys):
    for k in keys:
        if k in pv:
            m = VEC.search(pv[k])
            if m:
                return tuple(float(x) for x in m.groups())
    return None


def analyse(base):
    rows = parse(r'%s\projectiles\%s.csv' % (ROOT, base))
    ser = vs.load_series(r'%s\csv\%s.csv' % (ROOT, base))
    import va_silent2 as v2
    pos = v2.load_pos(r'%s\csv\%s.csv' % (ROOT, base))
    hurts = defaultdict(list)
    for (th, a, v) in v2.load_hurt(r'%s\events\%s.csv' % (ROOT, base)):
        hurts[a].append((th, v))
    out = []
    for tick, ent, cls, vw, pv in rows:
        if cls == 'CTFProjectile_Rocket':
            vel = vec_of(pv, 'DT_TFBaseRocket.m_vInitialVelocity')
            if pv.get('DT_TFBaseRocket.m_iDeflected', '0') not in ('0', ''):
                continue
            kind = 'rocket'
        elif cls == 'CTFGrenadePipebombProjectile':
            vel = vec_of(pv, 'DT_TFWeaponBaseGrenadeProj.m_vInitialVelocity')
            if pv.get('DT_TFWeaponBaseGrenadeProj.m_iDeflected', '0') not in ('0', ''):
                continue
            kind = 'pipe'
        else:
            continue
        if kind == 'pipe' and pv.get('DT_TFProjectile_Pipebomb.m_iType', '0') != '0':
            continue                     # stickies (type 1/2) detonate on command; only grenade-launcher pipes hit directly
        h = None
        for key in ('DT_BaseEntity.m_hOwnerEntity', 'DT_BaseGrenade.m_hThrower'):
            if key in pv and int(pv[key]) != 2097151:        # 2097151 = invalid handle
                h = pv[key]
                break
        if vel is None or h is None:
            continue
        owner = int(h) & 0x7FF
        if owner not in vw:
            continue
        sid, yaw, pitch, org, pclass, flags = vw[owner]
        if not sid:
            continue
        duck = bool(flags & FL_DUCKING)
        eye = (org[0], org[1], org[2] + (45.0 if duck else EYE.get(pclass, 68.0)))
        if kind == 'rocket':
            dact = ang_of(norm(vel))
            variants = [(Y, 8.0 if duck else -3.0) for Y in (12.0, -12.0, 0.0)]
            implied = [invert(dact, lambda y, p, Y=Y, Z=Z: rocket_dir(eye, y, p, Y, Z), (yaw, pitch)) for Y, Z in variants]
        else:
            # remove the +200 up component (u depends on the angle -> iterate)
            implied = []
            y, p = ang_of(norm(vel))
            for _ in range(8):
                f, r, u = vecs(y, p)
                fwd = norm(tuple(vel[i] - 200.0 * u[i] for i in range(3)))
                y, p = ang_of(fwd)
            implied = [(y, p)]
        # recorded view angles of the owner on the spawn tick and the 2 ticks before (fire can precede the snapshot).
        # Commands can arrive batched, so the firing command's angle may lie anywhere on the recorded path between
        # these ticks: sample the path, not just the tick angles.
        sd = ser.get(sid, {})
        pts = [sd[t] for t in (tick - 2, tick - 1) if t in sd] + [(yaw, pitch)]
        rec = []
        for a0, a1 in zip(pts, pts[1:]):
            for k in range(6):
                f_ = k / 6.0
                rec.append((a0[0] + vp.wrap(a1[0] - a0[0]) * f_, a0[1] + (a1[1] - a0[1]) * f_))
        rec.append((yaw, pitch))
        a_prev, a_next = sd.get(tick - 1), sd.get(tick + 1)
        speed = vp.gc_err(a_prev[0], a_prev[1], a_next[0], a_next[1]) / 2.0 if a_prev and a_next else float('nan')
        best_fixed = min(vp.gc_err(iy, ip, ry, rp) for iy, ip in implied for ry, rp in rec)
        # first: did this projectile hit an enemy? only those shots matter (rocket jumps / self damage are ignored)
        hit = None
        org0 = vec_of(pv, 'DT_TFBaseRocket.m_vecOrigin', 'DT_TFWeaponBaseGrenadeProj.m_vecOrigin')
        if org0 is not None:
            for (th, vic) in hurts.get(sid, ()):
                if tick < th <= tick + 120 and vic in pos and vic != sid:
                    pvx = pos[vic].get(th)
                    if pvx is None:
                        continue
                    dt = (th - tick) / 66.67
                    g = 0.0 if kind == 'rocket' else 800.0
                    rp_ = (org0[0] + vel[0] * dt, org0[1] + vel[1] * dt, org0[2] + vel[2] * dt - 0.5 * g * dt * dt)
                    d = math.sqrt((rp_[0] - pvx[0]) ** 2 + (rp_[1] - pvx[1]) ** 2 + (rp_[2] - pvx[2] - 40.0) ** 2)
                    if d < 70.0:
                        hit = (th - tick, d)
                        break
        if hit is None:
            continue
        stand = EYE.get(pclass, 68.0)
        # convergence distance from the impact-sampled map: trace the recorded view ray
        D_est = trace_view(GRID, pos, eye, yaw, pitch, tick, sid) if (kind == 'rocket' and GRID) else None
        if D_est is None:
            D_lo, D_hi, only2000 = 200.0, 2000.0, False         # unknown: anything the game allows
        elif D_est < 200.0:
            D_lo, D_hi, only2000 = 2000.0, 2000.0, True         # trace fraction below the 0.1 cutoff -> 2000
        else:
            D_lo, D_hi, only2000 = max(200.0, D_est * (1 - BAND)), min(2000.0, D_est * (1 + BAND)), False

        def legit_min(target):
            """Smallest launch-angle mismatch any legit configuration can explain, for launch angles `target`."""
            if kind != 'rocket':
                iy, ip = target
                return min(vp.gc_err(iy, ip, ry, rp) for ry, rp in rec)
            # Legit hypothesis, with what a demo cannot tell us left free:
            #   wall distance D in [200, 2000] (trace hit beyond the 0.1 cutoff, else 2000),
            #   eye height anywhere in the crouch transition (45..stand), Z offset -3 / +8, Y offset +12 / -12 / 0.
            best = 1e9
            for ry, rp in rec:
                for Y in (12.0, -12.0, 0.0):
                    for Z in (-3.0, 8.0):
                        for eh in (45.0, (45.0 + stand) / 2.0, stand):
                            e3 = (org[0], org[1], org[2] + eh)
                            fn = lambda D: (lambda a: vp.gc_err(a[0], a[1], target[0], target[1]))(ang_of(rocket_dir(e3, ry, rp, Y, Z, D)))
                            if only2000:
                                e = fn(2000.0)
                            else:
                                lo, hi = math.log(D_lo), math.log(D_hi)
                                for _ in range(14):              # golden-section on log D
                                    m1, m2 = lo + 0.382 * (hi - lo), lo + 0.618 * (hi - lo)
                                    if fn(math.exp(m1)) < fn(math.exp(m2)):
                                        hi = m2
                                    else:
                                        lo = m1
                                e = min(fn(math.exp((lo + hi) / 2)), fn(D_lo), fn(D_hi))
                                if D_est is None:
                                    e = min(e, fn(2000.0))
                            if e < best:
                                best = e
            return best

        tgt = dact if kind == 'rocket' else implied[0]
        best = legit_min(tgt)
        sims = {}
        if SIM and (len(out) % SIM_STRIDE == 0):
            # perfect-silent simulation: same shot, launch direction rotated by d degrees, recorded view unchanged
            phi = (tick * 2654435761 % 1000) / 1000.0 * 2 * math.pi
            for dd in SIM_DEG:
                rot = (tgt[0] + dd * math.cos(phi) / max(0.2, math.cos(math.radians(tgt[1]))), tgt[1] + dd * math.sin(phi))
                sims[dd] = legit_min(rot)
        out.append((kind, sid, tick, best, pitch, best_fixed, hit, speed, sims, D_est))
    return out


GRID = None


def main(argv):
    global GRID
    argv = [a for a in argv if not a.startswith('--')]
    if '--nomap' not in sys.argv:
        GRID, n = build_impact_grid(argv)
        print('impact-sampled map: %d world impact points in %d cells' % (n, len(GRID)), flush=True)
    allr = []
    for base in argv:
        r = analyse(base)
        allr += [(base,) + x for x in r]
        print('%s: %d projectiles checked' % (base, len(r)), flush=True)
    for kind in ('rocket', 'pipe'):
        v = sorted(x[4] for x in allr if x[1] == kind)
        if not v:
            continue
        n = len(v)
        q = lambda p: v[min(n - 1, int(n * p))]
        print('\n%s: n=%d  mismatch launch-angle vs recorded view (deg): p50=%.3f p90=%.3f p99=%.3f p99.9=%.2f max=%.2f' % (
            kind, n, q(.5), q(.9), q(.99), q(.999), v[-1]))
        print('  share > 0.5 / 1 / 2 / 5 deg: %.2f%% / %.2f%% / %.2f%% / %.2f%%' % tuple(
            100.0 * sum(1 for x in v if x > t) / n for t in (0.5, 1, 2, 5)))
        vf = sorted(x[6] for x in allr if x[1] == kind)
        print('  (fixed 2000-unit convergence, no wall model: p50=%.3f p90=%.3f p99=%.3f)' % (
            vf[n // 2], vf[int(n * .9)], vf[int(n * .99)]))
        vh = sorted(x[4] for x in allr if x[1] == kind and x[7] is not None)
        if vh:
            m = len(vh)
            print('  projectiles that HIT an enemy: n=%d  p50=%.3f p90=%.3f p99=%.3f max=%.2f | >1 / >2 / >5 deg: %.2f%% / %.2f%% / %.2f%%' % (
                m, vh[m // 2], vh[int(m * .9)], vh[min(m - 1, int(m * .99))], vh[-1],
                100.0 * sum(1 for x in vh if x > 1) / m, 100.0 * sum(1 for x in vh if x > 2) / m, 100.0 * sum(1 for x in vh if x > 5) / m))
    print('\nper player: projectiles, share > 2 deg, max mismatch')
    per = defaultdict(list)
    for x in allr:
        per[(x[1], x[2])].append(x[4])
    for (kind, sid), v in sorted(per.items(), key=lambda kv: -sum(1 for x in kv[1] if x > 2) / len(kv[1])):
        if len(v) >= 20:
            print('  %-6s %d  n=%5d  >2deg %5.1f%%  max %.1f' % (kind, sid, len(v), 100.0 * sum(1 for x in v if x > 2) / len(v), max(v)))
    print('\nhits by mouse speed at the shot (legit batching scales with speed; perfect silent does not):')
    for lo, hi, nm in ((0, 0.5, 'still <0.5 deg/tick'), (0.5, 2, 'medium'), (2, 6, 'fast'), (6, 999, 'flick')):
        v = sorted(x[4] for x in allr if x[7] is not None and lo <= x[8] < hi)
        if v:
            m = len(v)
            print('  %-20s n=%4d  p50=%.3f p90=%.3f max=%.2f  >1deg %.1f%%' % (nm, m, v[m // 2], v[int(m * .9)], v[-1], 100.0 * sum(1 for x in v if x > 1) / m))
    if SIM:
        for kind in ('rocket', 'pipe'):
            legit = sorted(x[4] for x in allr if x[1] == kind)
            simr = [x for x in allr if x[1] == kind and x[9]]
            if not legit or not simr:
                continue
            thr = {'max legit + 0.3': legit[-1] + 0.3, 'legit p99': legit[int(len(legit) * .99)]}
            print('\nPERFECT-SILENT simulation, %s hits (launch direction rotated, recorded view untouched), n=%d' % (kind, len(simr)))
            for nm, t in thr.items():
                cells = []
                for dd in SIM_DEG:
                    cells.append('%g deg: %5.1f%%' % (dd, 100.0 * sum(1 for x in simr if x[9][dd] > t) / len(simr)))
                print('  threshold %-16s %.2f deg -> caught  %s' % (nm, t, '  '.join(cells)))
            if kind == 'rocket':
                t = thr['max legit + 0.3']
                for lab, sub in (('convergence known from map', [x for x in simr if x[10] is not None]),
                                 ('convergence unknown', [x for x in simr if x[10] is None])):
                    if sub:
                        print('    %-28s n=%4d  ' % (lab, len(sub)) + '  '.join(
                            '%g deg: %5.1f%%' % (dd, 100.0 * sum(1 for x in sub if x[9][dd] > t) / len(sub)) for dd in SIM_DEG))
            for lo, hi, nm in ((0, 2, 'mouse < 2 deg/tick'), (2, 999, 'mouse >= 2 deg/tick')):
                sub = [x for x in simr if lo <= x[8] < hi]
                t = thr['max legit + 0.3']
                if sub:
                    print('    %-20s n=%4d  ' % (nm, len(sub)) + '  '.join(
                        '%g deg: %5.1f%%' % (dd, 100.0 * sum(1 for x in sub if x[9][dd] > t) / len(sub)) for dd in SIM_DEG))
    print('\nper player, projectiles that HIT: n, share > 1 deg, max')
    ph = defaultdict(list)
    for x in allr:
        if x[7] is not None:
            ph[(x[1], x[2])].append(x[4])
    for (kind, sid), v in sorted(ph.items(), key=lambda kv: -max(kv[1])):
        if len(v) >= 5:
            print('  %-6s %d  n=%4d  >1deg %5.1f%%  max %.2f' % (kind, sid, len(v), 100.0 * sum(1 for x in v if x > 1) / len(v), max(v)))
    print('\ntop 12 mismatches among HITS:')
    for x in sorted([x for x in allr if x[7] is not None], key=lambda x: -x[4])[:12]:
        print('  %s %-6s %d tick %d mismatch %.2f deg (pitch %.1f, mouse %.2f deg/tick, hit after %d ticks)' % (
            x[0][6:23], x[1], x[2], x[3], x[4], x[5], x[8], x[7][0]))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
