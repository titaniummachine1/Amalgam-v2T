// Silent-aim detector: stacked log-likelihood ratio per hitscan shot + player-level "court" verdict.
// Port of amalgam/ml (va_llr / va_tune / va_player). The frozen model (tuned parameters, legit-noise scales,
// gap-interpolation weights, shot-score -> likelihood-ratio table, clean-play verdict thresholds) lives in
// models/silent_aim_model.json and is compiled in. Documentation: amalgam/ml/SILENT_AIM.md.
//
// Per shot (hit vs real victim, miss vs nearest opponent), at the tick the weapon fired:
//   counterfactual = 2nd-order polynomial through the 3 ticks either side (the shot tick itself is excluded)
//   residual e     = observed angle - counterfactual, split along / across the mouse motion
//   H0 legit       = heavy-tailed noise, scale by speed regime, widened when past/future extrapolations disagree
//   H1 silent aim  = override onto head / chest / feet of the target, or a generic override anywhere
//   score          = max over +-2 ticks of log p(H1) - log p(H0), then calibrated to a likelihood ratio
// Per player: G = max_pi sum log(1 - pi + pi * LR_i), innocent by default; verdict thresholds come from clean play
// with the same number of shots, cheater threshold includes a safety margin.
use std::collections::{HashMap, HashSet};

use anyhow::Error;
use serde_json::{json, Value};
use steamid_ng::SteamID;
use tf_demo_parser::demo::data::DemoTick;
use tf_demo_parser::demo::gamevent::GameEvent;
use tf_demo_parser::demo::message::{gameevent::GameEventMessage, Message};
use tf_demo_parser::demo::sendprop::SendPropIdentifier;
use tf_demo_parser::{MessageType, ParserState};

use crate::base::cheat_analyser_base::{CheatAnalyserState, PlayerState};
use crate::lib::algorithm::{CheatAlgorithm, Detection};
use crate::lib::parameters::{get_parameter_value, Parameter, Parameters};

const MODEL_JSON: &str = include_str!("../../models/silent_aim_model.json");

struct Model {
    th: Vec<f64>,
    scales: [(f64, f64); 4],
    edges: [f64; 3],
    g: f64,
    poly_offs: Vec<i64>,
    poly_w: Vec<f64>,
    z_offs: Vec<f64>,
    win: Vec<i64>,
    lr_edges: Vec<f64>,
    lr_values: Vec<f64>,
    pi_grid: Vec<f64>,
    verdict: Vec<(f64, f64, f64)>, // shots, suspicious_G, cheater_G
    guard: u32,
    hit_lag: u32,
    miss_win: u32,
    near_max: f64,
    /// v4: smoothing-spline weight rows for sub-tick offsets k = -2..2 (closest point is used); None = polynomial
    spline: Option<(Vec<i64>, Vec<Vec<f64>>)>,
    /// v4: personal combat inertia
    inertia: Option<Inertia>,
}

struct Inertia {
    gamma: f64,
    pop: [f64; 4],
    clamp: (f64, f64),
    min_n: usize,
    win: u32,
    skip: u32,
}

fn fv(v: &Value) -> f64 {
    v.as_f64().unwrap_or(0.0)
}

impl Model {
    fn load() -> Self {
        let m: Value = serde_json::from_str(MODEL_JSON).expect("silent_aim_model.json");
        let names = [
            "nu", "kappa", "floor", "wfb", "h.s_head", "h.s_chest", "h.s_feet", "h.lw_head", "h.lw_chest", "p.s_head",
            "p.s_chest", "p.s_feet", "p.lw_head", "p.lw_chest", "lw_gen", "gen_R",
        ];
        let th = names.iter().map(|n| fv(&m["theta"][n])).collect();
        let mut scales = [(0.0, 0.0); 4];
        for r in 0..4 {
            let s = &m["scales"][r.to_string()];
            scales[r] = (fv(&s[0]), fv(&s[1]));
        }
        let e = &m["regime_edges_deg_per_tick"];
        let arr = |k: &str| -> Vec<f64> { m[k].as_array().map(|a| a.iter().map(fv).collect()).unwrap_or_default() };
        let spline = m.get("spline").map(|s| {
            let offs: Vec<i64> = s["offsets"].as_array().unwrap().iter().map(|v| v.as_i64().unwrap()).collect();
            let rows: Vec<Vec<f64>> = (-2i64..=2)
                .map(|k| s["rows"][k.to_string()].as_array().unwrap().iter().map(fv).collect())
                .collect();
            (offs, rows)
        });
        let inertia = m.get("inertia").map(|i| {
            let mut pop = [0.0; 4];
            for r in 0..4 {
                pop[r] = fv(&i["pop_median_accel"][r.to_string()]);
            }
            Inertia {
                gamma: fv(&i["gamma"]),
                pop,
                clamp: (fv(&i["clamp"][0]), fv(&i["clamp"][1])),
                min_n: i["min_samples"].as_u64().unwrap_or(200) as usize,
                win: i["combat_win"].as_u64().unwrap_or(11) as u32,
                skip: i["combat_skip"].as_u64().unwrap_or(2) as u32,
            }
        });
        Model {
            th,
            scales,
            edges: [fv(&e[0]), fv(&e[1]), fv(&e[2])],
            g: fv(&m["extrap_g"]),
            poly_offs: m["poly_offsets"].as_array().map(|a| a.iter().map(|v| v.as_i64().unwrap()).collect()).unwrap_or_default(),
            poly_w: arr("poly_weights"),
            spline,
            inertia,
            z_offs: arr("z_offsets"),
            win: m["window_offsets"].as_array().unwrap().iter().map(|v| v.as_i64().unwrap()).collect(),
            lr_edges: arr("lr_edges"),
            lr_values: arr("lr_values"),
            pi_grid: arr("pi_grid"),
            verdict: m["verdict"]
                .as_array()
                .unwrap()
                .iter()
                .map(|v| (fv(&v["shots"]), fv(&v["suspicious_G"]), fv(&v["cheater_G"])))
                .collect(),
            guard: m["spawn_guard_ticks"].as_u64().unwrap_or(12) as u32,
            hit_lag: m["hit_max_lag_ticks"].as_u64().unwrap_or(2) as u32,
            miss_win: m["miss_window_ticks"].as_u64().unwrap_or(4) as u32,
            near_max: fv(&m["nearest_max_dist"]),
        }
    }

    /// thresholds (suspicious, cheater) for a player with n shots, interpolated in log(n)
    fn thresholds(&self, n: usize) -> (f64, f64) {
        let x = (n.max(1) as f64).ln();
        let v = &self.verdict;
        if x <= v[0].0.ln() {
            return (v[0].1, v[0].2);
        }
        for i in 1..v.len() {
            let (x0, x1) = (v[i - 1].0.ln(), v[i].0.ln());
            if x <= x1 {
                let f = (x - x0) / (x1 - x0);
                return (v[i - 1].1 + f * (v[i].1 - v[i - 1].1), v[i - 1].2 + f * (v[i].2 - v[i - 1].2));
            }
        }
        let l = v[v.len() - 1];
        (l.1, l.2)
    }

    fn cal(&self, x: f64) -> f64 {
        let i = self.lr_edges.partition_point(|e| *e <= x); // == bisect_right
        self.lr_values[i]
    }
}

type Ang = (f64, f64);
type Pos = (f64, f64, f64);

fn wrap(a: f64) -> f64 {
    (a + 180.0).rem_euclid(360.0) - 180.0
}
fn gc(y1: f64, p1: f64, y2: f64, p2: f64) -> f64 {
    let (a1, b1, a2, b2) = (y1.to_radians(), p1.to_radians(), y2.to_radians(), p2.to_radians());
    let c = b1.sin() * b2.sin() + b1.cos() * b2.cos() * (a1 - a2).cos();
    c.clamp(-1.0, 1.0).acos().to_degrees()
}
fn tan(dy: f64, dp: f64, pitch: f64) -> (f64, f64) {
    (dy * pitch.to_radians().cos(), dp)
}
fn head_angles(pa: Pos, pv: Pos) -> Ang {
    let (dx, dy, dz) = (pv.0 - pa.0, pv.1 - pa.1, pv.2 - pa.2);
    (dy.atan2(dx).to_degrees(), (-dz).atan2(dx.hypot(dy).max(1.0)).to_degrees())
}

struct ShotGeo {
    ep: f64,
    en: f64,
    dfb: f64,
    reg: usize,
    e: (f64, f64),
    hv: Vec<(f64, f64)>,
    kin: f64,
}

struct Shot {
    tick: u32,
    kind: &'static str,
    victim: u64,
    raw: f64,
    log_lr: f64,
    override_deg: f64,
    traj_head_deg: f64,
    lands_head_deg: f64,
    reg: usize,
}

/// Hitscan weapon server classes (scout/heavy/sniper/spy/engineer guns, every shotgun, SMG). Projectile and
/// flame weapons (rockets, pipes, stickies, syringes, flamethrower, crossbow, Rescue Ranger) are not scored:
/// aiming at the ground and sticky/rocket jumps produce flicks that are not silent aim.
fn is_hitscan_class(name: &str) -> bool {
    const YES: [&str; 10] = ["ScatterGun", "Pistol", "Shotgun", "Minigun", "SniperRifle", "SMG", "Revolver", "Handgun", "SodaPopper", "PEPBrawler"];
    const NO: [&str; 1] = ["BuildingRescue"];
    YES.iter().any(|k| name.contains(k)) && !NO.iter().any(|k| name.contains(k))
}

#[derive(Default)]
pub struct SilentAimLLR {
    ent_class: HashMap<u32, String>,
    weapon: HashMap<u64, HashMap<u32, bool>>, // player -> tick -> holding a hitscan weapon
    ser: HashMap<u64, HashMap<u32, Ang>>,
    pos: HashMap<u64, HashMap<u32, Pos>>,
    fires: HashMap<u64, Vec<u32>>,
    hurt: Vec<(u32, u64, u64)>,
    resets: HashMap<u64, Vec<u32>>,
    params: Parameters,
}

impl SilentAimLLR {
    pub fn new() -> Self {
        Self {
            params: HashMap::from([
                ("min_shots".to_string(), Parameter::Int(30)),
                ("moment_min_log_lr".to_string(), Parameter::Float(2.0)),
                ("max_moments_per_player".to_string(), Parameter::Int(30)),
                // safety floor for conviction (pro players with very fast flicks): below it, at most "suspicious"
                ("min_cheater_G".to_string(), Parameter::Float(10.0)),
                // harm principle: weight of a MISS's positive evidence (0 = only damage-dealing shots can prosecute)
                ("miss_evidence_weight".to_string(), Parameter::Float(0.0)),
            ]),
            ..Default::default()
        }
    }
}

struct Ctx<'a> {
    m: &'a Model,
    ser: &'a HashMap<u64, HashMap<u32, Ang>>,
    pos: &'a HashMap<u64, HashMap<u32, Pos>>,
    kin: &'a HashMap<u64, f64>, // personal inertia multiplier (ratio^gamma), 1 if unknown
}

impl<'a> Ctx<'a> {
    fn extrap(&self, a1: Ang, a3: Ang) -> Ang {
        let vy = wrap(a1.0 - a3.0) / 2.0;
        let vp = (a1.1 - a3.1) / 2.0;
        (a1.0 + self.m.g * vy, (a1.1 + self.m.g * vp).clamp(-89.0, 89.0))
    }
    fn regime(&self, v: f64) -> usize {
        let e = self.m.edges;
        if v < e[0] { 0 } else if v < e[1] { 1 } else if v < e[2] { 2 } else { 3 }
    }
    /// -> (e, uh, nh, ty, tp, reg, dfb), mirrors va_llr.resid (poly2_3 trajectory, dfb trust term)
    fn resid(&self, sd: &HashMap<u32, Ang>, c: u32) -> Option<((f64, f64), (f64, f64), (f64, f64), f64, f64, usize, f64)> {
        if c < 3 {
            return None;
        }
        let cur = *sd.get(&c)?;
        let (pre1, pre2, pre3) = (*sd.get(&(c - 1))?, *sd.get(&(c - 2))?, *sd.get(&(c - 3))?);
        let (post1, post2, post3) = (*sd.get(&(c + 1))?, *sd.get(&(c + 2))?, *sd.get(&(c + 3))?);
        let _ = (pre2, post2);
        let vpre = gc(pre1.0, pre1.1, pre3.0, pre3.1) / 2.0;
        let vpost = gc(post1.0, post1.1, post3.0, post3.1) / 2.0;
        let reg = self.regime(vpre.max(vpost));
        let (fy, fp) = self.extrap(pre1, pre3);
        let (by, bp) = self.extrap(post1, post3);
        let (ty, tp) = if let Some((offs, rows)) = &self.m.spline {
            // v4: smoothing-spline path through the neighbours (the shot tick itself excluded), sampled at sub-tick
            // offsets -0.5..+0.5 tick; take the point closest to the observed angle (command timing jitter)
            let mut vals = Vec::with_capacity(offs.len());
            for o in offs {
                let a = *sd.get(&((c as i64 + o) as u32))?;
                vals.push((wrap(a.0 - pre1.0), a.1));
            }
            let mut best: Option<(f64, f64, f64)> = None;
            for row in rows {
                let sy: f64 = row.iter().zip(vals.iter()).map(|(w, v)| w * v.0).sum();
                let sp: f64 = row.iter().zip(vals.iter()).map(|(w, v)| w * v.1).sum();
                let (py, pp) = (pre1.0 + sy, sp.clamp(-89.0, 89.0));
                let dd = gc(cur.0, cur.1, py, pp);
                if best.is_none_or(|b| dd < b.0) {
                    best = Some((dd, py, pp));
                }
            }
            let b = best?;
            (b.1, b.2)
        } else {
            // polynomial gap interpolation (offsets exclude 0)
            let mut sy = 0.0;
            let mut sp = 0.0;
            for (o, w) in self.m.poly_offs.iter().zip(self.m.poly_w.iter()) {
                let a = *sd.get(&((c as i64 + o) as u32))?;
                sy += w * wrap(a.0 - pre1.0);
                sp += w * a.1;
            }
            (pre1.0 + sy, sp.clamp(-89.0, 89.0))
        };
        let e = tan(wrap(cur.0 - ty), cur.1 - tp, tp);
        let u = tan(wrap(post1.0 - pre1.0) / 2.0, (post1.1 - pre1.1) / 2.0, tp);
        let un = u.0.hypot(u.1);
        let uh = if un > 0.05 { (u.0 / un, u.1 / un) } else { (1.0, 0.0) };
        let nh = (-uh.1, uh.0);
        let d = tan(wrap(by - fy), bp - fp, tp);
        let dfb = d.0.hypot(d.1);
        Some((e, uh, nh, ty, tp, reg, dfb))
    }
    fn record(&self, a: u64, v: u64, t_imp: u32, c0: u32) -> Vec<ShotGeo> {
        let mut out = Vec::new();
        let (sd, pa_map) = match (self.ser.get(&a), self.pos.get(&a)) {
            (Some(s), Some(p)) => (s, p),
            _ => return out,
        };
        let pv = match self.pos.get(&v).and_then(|p| p.get(&t_imp)) {
            Some(p) => *p,
            None => return out,
        };
        for o in &self.m.win {
            let c = (c0 as i64 + o) as u32;
            let r = self.resid(sd, c);
            let pa = pa_map.get(&c);
            if let (Some((e, uh, nh, ty, tp, reg, dfb)), Some(pa)) = (r, pa) {
                let hv = self
                    .m
                    .z_offs
                    .iter()
                    .map(|zo| {
                        let (hy, hp) = head_angles(*pa, (pv.0, pv.1, pv.2 + zo - 68.0));
                        tan(wrap(hy - ty), hp - tp, tp)
                    })
                    .collect();
                let kin = self.kin.get(&a).copied().unwrap_or(1.0);
                out.push(ShotGeo { ep: e.0 * uh.0 + e.1 * uh.1, en: e.0 * nh.0 + e.1 * nh.1, dfb, reg, e, hv, kin });
            }
        }
        out
    }
    /// -> (best LLR, index of the best window tick)
    fn llr(&self, rec: &[ShotGeo]) -> Option<(f64, usize)> {
        if rec.is_empty() {
            return None;
        }
        let th = &self.m.th;
        let nu = th[0];
        let c0 = libm_lgamma((nu + 1.0) / 2.0) - libm_lgamma(nu / 2.0) - 0.5 * (nu * std::f64::consts::PI).ln();
        let (kappa, floor, wfb) = (th[1], th[2], th[3]);
        let sg = [th[4], th[5], th[6]];
        let lw = [th[7], th[8], 0.0, th[14]];
        let mx = lw.iter().cloned().fold(f64::MIN, f64::max);
        let z: f64 = lw.iter().map(|x| (x - mx).exp()).sum();
        let lwn: Vec<f64> = lw.iter().map(|x| x - mx - z.ln()).collect();
        let gen_r = th[15];
        let gen_term = lwn[3] - (std::f64::consts::PI * gen_r * gen_r).ln();
        let logt = |x: f64, s: f64| c0 - s.ln() - (nu + 1.0) / 2.0 * (1.0 + (x / s).powi(2) / nu).ln();
        let mut best = (f64::MIN, 0usize);
        for (i, g) in rec.iter().enumerate() {
            let (s_al, s_ac) = self.m.scales[g.reg];
            let sp = floor.max(kappa * s_al * g.kin).hypot(wfb * g.dfb);
            let sn = floor.max(kappa * s_ac * g.kin).hypot(wfb * g.dfb);
            let l0 = logt(g.ep, sp) + logt(g.en, sn);
            let mut terms: Vec<f64> = (0..3)
                .map(|k| {
                    let s2 = sg[k] * sg[k];
                    let (dx, dy) = (g.e.0 - g.hv[k].0, g.e.1 - g.hv[k].1);
                    lwn[k] - (2.0 * std::f64::consts::PI * s2).ln() - (dx * dx + dy * dy) / (2.0 * s2)
                })
                .collect();
            if g.e.0 * g.e.0 + g.e.1 * g.e.1 <= gen_r * gen_r {
                terms.push(gen_term);
            }
            let mm = terms.iter().cloned().fold(f64::MIN, f64::max);
            let l1 = mm + terms.iter().map(|x| (x - mm).exp()).sum::<f64>().ln();
            if l1 - l0 > best.0 {
                best = (l1 - l0, i);
            }
        }
        Some(best)
    }
    fn nearest(&self, a: u64, c: u32) -> Option<u64> {
        let pa = self.pos.get(&a)?.get(&c)?;
        let mut best = None;
        let mut bd = self.m.near_max * self.m.near_max;
        for (o, pm) in self.pos.iter() {
            if *o == a || !self.ser.contains_key(o) {
                continue;
            }
            if let Some(q) = pm.get(&c) {
                let d = (q.0 - pa.0).powi(2) + (q.1 - pa.1).powi(2);
                if d < bd {
                    bd = d;
                    best = Some(*o);
                }
            }
        }
        best
    }
}

/// log-gamma via Lanczos (std has no stable lgamma)
fn libm_lgamma(x: f64) -> f64 {
    const G: f64 = 7.0;
    const C: [f64; 9] = [
        0.999_999_999_999_809_9, 676.520_368_121_885_1, -1_259.139_216_722_402_8, 771.323_428_777_653_1,
        -176.615_029_162_140_6, 12.507_343_278_686_905, -0.138_571_095_265_720_12, 9.984_369_578_019_572e-6,
        1.505_632_735_149_311_6e-7,
    ];
    if x < 0.5 {
        return (std::f64::consts::PI / (std::f64::consts::PI * x).sin()).ln() - libm_lgamma(1.0 - x);
    }
    let x = x - 1.0;
    let mut a = C[0];
    let t = x + G + 0.5;
    for (i, c) in C.iter().enumerate().skip(1) {
        a += c / (x + i as f64);
    }
    0.5 * (2.0 * std::f64::consts::PI).ln() + (x + 0.5) * t.ln() - t + a.ln()
}

impl<'a> CheatAlgorithm<'a> for SilentAimLLR {
    fn default(&self) -> bool {
        true
    }

    fn algorithm_name(&self) -> &str {
        "silent_aim"
    }

    fn params(&mut self) -> Option<&mut Parameters> {
        Some(&mut self.params)
    }

    fn handled_messages(&self) -> Result<Vec<MessageType>, bool> {
        Ok(vec![MessageType::GameEvent, MessageType::TempEntities, MessageType::PacketEntities])
    }

    fn on_tick(&mut self, state: &CheatAnalyserState, _: &ParserState) -> Result<Vec<Detection>, Error> {
        let t = u32::from(state.tick);
        for p in state.players.iter().filter(|p| {
            p.in_pvs && p.state == PlayerState::Alive && p.info.as_ref().is_some_and(|i| i.steam_id != "BOT")
        }) {
            let info = p.info.as_ref().unwrap();
            let id = match SteamID::from_steam3(&info.steam_id) {
                Ok(s) => u64::from(s),
                Err(_) => continue,
            };
            self.ser.entry(id).or_default().insert(t, (p.view_angle as f64, p.pitch_angle as f64));
            self.pos
                .entry(id)
                .or_default()
                .insert(t, (p.position.x as f64, p.position.y as f64, p.position.z as f64));
            let hs = self.ent_class.get(&p.active_weapon).is_some_and(|c| is_hitscan_class(c));
            self.weapon.entry(id).or_default().insert(t, hs);
        }
        Ok(vec![])
    }

    fn on_message(&mut self, message: &Message, state: &CheatAnalyserState, ps: &ParserState, tick: DemoTick) -> Result<Vec<Detection>, Error> {
        let t = u32::from(tick);
        match message {
            Message::PacketEntities(pe) => {
                for ent in &pe.entities {
                    let name = &ps.server_classes[usize::from(ent.server_class)].name;
                    self.ent_class.insert(u32::from(ent.entity_index), name.to_string());
                }
            }
            Message::GameEvent(GameEventMessage { event, .. }) => match event {
                GameEvent::PlayerHurt(h) => {
                    let a = state.get_id64_from_userid(h.attacker.into()).unwrap_or(0);
                    let v = state.get_id64_from_userid(h.user_id.into()).unwrap_or(0);
                    if a != 0 && v != 0 && a != v {
                        self.hurt.push((t, a, v));
                    }
                }
                GameEvent::PlayerSpawn(s) => {
                    if let Some(a) = state.get_id64_from_userid(s.user_id.into()) {
                        self.resets.entry(a).or_default().push(t);
                    }
                }
                GameEvent::PlayerTeleported(s) => {
                    if let Some(a) = state.get_id64_from_userid(s.user_id.into()) {
                        self.resets.entry(a).or_default().push(t);
                    }
                }
                _ => {}
            },
            Message::TempEntities(msg) => {
                for event in &msg.events {
                    let class = &ps.server_classes[usize::from(event.class_id)].name;
                    if matches!(class.as_str(), "CTEFireBullets" | "CTEPlayerAnimEvent") {
                        const BULLETS_PLAYER: SendPropIdentifier = SendPropIdentifier::new("DT_TEFireBullets", "m_iPlayer");
                        const ANIM_PLAYER: SendPropIdentifier = SendPropIdentifier::new("DT_TEPlayerAnimEvent", "m_hPlayer");
                        if let Some(prop) = event.props.iter().find(|p| matches!(p.identifier, BULLETS_PLAYER | ANIM_PLAYER)) {
                            if let Some(id64) = i64::try_from(&prop.value)
                                .ok()
                                .and_then(|id| id.try_into().ok())
                                .map(|id| crate::util::helpers::handle_to_entid(id))
                                .and_then(|id| state.entid_to_userid.get(&id))
                                .and_then(|uid| state.userid_to_id64.get(uid))
                            {
                                self.fires.entry(*id64).or_default().push(t);
                            }
                        }
                    }
                }
            }
            _ => {}
        }
        Ok(vec![])
    }

    fn finish(&mut self) -> Result<Vec<Detection>, Error> {
        let m = Model::load();
        let min_shots: i32 = get_parameter_value(&self.params, "min_shots");
        let moment_min: f32 = get_parameter_value(&self.params, "moment_min_log_lr");
        let max_moments: i32 = get_parameter_value(&self.params, "max_moments_per_player");
        let min_cheater_g: f32 = get_parameter_value(&self.params, "min_cheater_G");
        let miss_w: f64 = get_parameter_value::<f32>(&self.params, "miss_evidence_weight") as f64;
        for v in self.fires.values_mut() {
            v.sort();
        }
        // spawn/teleport guard
        let mut guard: HashMap<u64, HashSet<u32>> = HashMap::new();
        for (a, ts) in &self.resets {
            let g = guard.entry(*a).or_default();
            for t in ts {
                for k in t.saturating_sub(m.guard)..=t + m.guard {
                    g.insert(k);
                }
            }
        }
        let guarded = |a: &u64, t: u32| guard.get(a).is_some_and(|g| g.contains(&t));
        // v4 personal combat inertia: each player's median angular acceleration per speed regime on COMBAT ticks
        // (+-win ticks around hitscan-like damage he dealt, +-skip around each damage tick excluded), relative to
        // the population; multiplier = clamp(median over regimes)^gamma. Mirrors ml/va_inertia.py (COMBAT=True).
        let mut kin: HashMap<u64, f64> = HashMap::new();
        if let Some(inr) = &m.inertia {
            let mut dmg: HashMap<u64, HashSet<u32>> = HashMap::new();
            let mut seen_d = HashSet::new();
            for (t, a, v) in &self.hurt {
                let (Some(fs), Some(sa)) = (self.fires.get(a), self.ser.get(a)) else { continue };
                if !self.ser.contains_key(v) {
                    continue;
                }
                let i = fs.partition_point(|x| *x <= *t);
                if i == 0 || t - fs[i - 1] > 90 {
                    continue;
                }
                let f = fs[i - 1];
                if !seen_d.insert((*a, f, *v)) || guarded(a, f) || !sa.contains_key(&f) || !self.pos.get(v).is_some_and(|p| p.contains_key(t)) {
                    continue;
                }
                if t - f <= m.hit_lag {
                    dmg.entry(*a).or_default().insert(*t);
                }
            }
            for (a, ts) in &dmg {
                let sd = &self.ser[a];
                let mut ticks: HashSet<u32> = HashSet::new();
                for t in ts {
                    for k in t.saturating_sub(inr.win)..=t + inr.win {
                        ticks.insert(k);
                    }
                }
                for t in ts {
                    for k in t.saturating_sub(inr.skip)..=t + inr.skip {
                        ticks.remove(&k);
                    }
                }
                let mut per: [Vec<f64>; 4] = Default::default();
                for t in ticks {
                    if t == 0 || !sd.contains_key(&t) || guarded(a, t) {
                        continue;
                    }
                    let (Some(p0), Some(p1), Some(p2)) = (sd.get(&(t - 1)), sd.get(&t), sd.get(&(t + 1))) else { continue };
                    let dy = if wrap(p2.0 - p0.0).abs() < 90.0 { wrap(p2.0 - 2.0 * p1.0 + p0.0) } else { 0.0 };
                    let d2 = tan(dy, p2.1 - 2.0 * p1.1 + p0.1, p1.1);
                    let v = gc(p0.0, p0.1, p2.0, p2.1) / 2.0;
                    let e = m.edges;
                    let r = if v < e[0] { 0 } else if v < e[1] { 1 } else if v < e[2] { 2 } else { 3 };
                    per[r].push(d2.0.hypot(d2.1));
                }
                let mut rs: Vec<f64> = Vec::new();
                for r in 0..4 {
                    if per[r].len() >= inr.min_n && inr.pop[r] > 1e-6 {
                        per[r].sort_by(|x, y| x.partial_cmp(y).unwrap());
                        let med = per[r][per[r].len() / 2];
                        if med > 1e-6 {
                            rs.push(med / inr.pop[r]);
                        }
                    }
                }
                if !rs.is_empty() {
                    rs.sort_by(|x, y| x.partial_cmp(y).unwrap());
                    let ratio = rs[rs.len() / 2].clamp(inr.clamp.0, inr.clamp.1);
                    kin.insert(*a, ratio.powf(inr.gamma));
                }
            }
        }
        let hitscan_only = std::env::var("SILENT_AIM_ALL_WEAPONS").is_err();
        // weapon held on the shot tick (looks back a few ticks: the weapon prop is only sent when it changes)
        let hitscan_at = |a: &u64, f: u32| -> bool {
            if !hitscan_only {
                return true;
            }
            let Some(w) = self.weapon.get(a) else { return false };
            (0..4).find_map(|k| w.get(&f.saturating_sub(k))).copied().unwrap_or(false)
        };
        // SELF-TEST ONLY (off unless the env var is set): SILENT_AIM_SELFTEST=<steamid64>:<share 0..1>
        // overrides that player's view angle onto the victim's head on that share of his hitscan hits, to
        // demonstrate the conviction path. Never set this when analysing real cases.
        if let Ok(spec) = std::env::var("SILENT_AIM_SELFTEST") {
            if let Some((pid, share)) = spec.split_once(':') {
                if let (Ok(pid), Ok(share)) = (pid.parse::<u64>(), share.parse::<f64>()) {
                    let mut n = 0u64;
                    for (t, a, v) in self.hurt.clone() {
                        if a != pid {
                            continue;
                        }
                        let Some(fs) = self.fires.get(&a) else { continue };
                        let i = fs.partition_point(|x| *x <= t);
                        if i == 0 || t - fs[i - 1] > m.hit_lag {
                            continue;
                        }
                        let f = fs[i - 1];
                        n += 1;
                        if ((n.wrapping_mul(2654435761) % 1000) as f64) >= share * 1000.0 {
                            continue;
                        }
                        if let (Some(pa), Some(pv)) = (self.pos.get(&a).and_then(|p| p.get(&f)), self.pos.get(&v).and_then(|p| p.get(&t))) {
                            let h = head_angles(*pa, *pv);
                            if let Some(sd) = self.ser.get_mut(&a) {
                                if sd.contains_key(&f) {
                                    sd.insert(f, h);
                                }
                            }
                        }
                    }
                }
            }
        }
        let ctx = Ctx { m: &m, ser: &self.ser, pos: &self.pos, kin: &kin };
        let mut shots: HashMap<u64, Vec<Shot>> = HashMap::new();
        let mut hurt_by: HashMap<u64, HashSet<u32>> = HashMap::new();
        for (t, a, _) in &self.hurt {
            hurt_by.entry(*a).or_default().insert(*t);
        }
        let mut score_shot = |a: u64, v: u64, t: u32, f: u32, kind: &'static str, out: &mut HashMap<u64, Vec<Shot>>| {
            let rec = ctx.record(a, v, t, f);
            if let Some((raw, bi)) = ctx.llr(&rec) {
                let g = &rec[bi];
                let th = g.hv[0];
                out.entry(a).or_default().push(Shot {
                    tick: f,
                    kind,
                    victim: v,
                    raw,
                    log_lr: m.cal(raw),
                    override_deg: g.e.0.hypot(g.e.1),
                    traj_head_deg: th.0.hypot(th.1),
                    lands_head_deg: (g.e.0 - th.0).hypot(g.e.1 - th.1),
                    reg: g.reg,
                });
            }
        };
        // hits (hitscan-like: damage within hit_lag ticks of the last shot)
        let mut seen = HashSet::new();
        for (t, a, v) in &self.hurt {
            let (Some(fs), true, true) = (self.fires.get(a), self.ser.contains_key(a), self.ser.contains_key(v)) else { continue };
            let i = fs.partition_point(|x| *x <= *t);
            if i == 0 {
                continue;
            }
            let f = fs[i - 1];
            if t - f > 90 || !seen.insert((*a, f, *v)) {
                continue;
            }
            if guarded(a, f) || !self.ser[a].contains_key(&f) || !self.pos.get(v).is_some_and(|p| p.contains_key(t)) {
                continue;
            }
            if t - f <= m.hit_lag && hitscan_at(a, f) {
                score_shot(*a, *v, *t, f, "hit", &mut shots);
            }
        }
        // misses: shot with no damage within +-miss_win ticks, target = nearest opponent
        for (a, fs) in &self.fires {
            let Some(sd) = self.ser.get(a) else { continue };
            for f in fs {
                if !sd.contains_key(f) || guarded(a, *f) || !hitscan_at(a, *f) {
                    continue;
                }
                if let Some(hb) = hurt_by.get(a) {
                    if (f.saturating_sub(m.miss_win)..=f + m.miss_win).any(|k| hb.contains(&k)) {
                        continue;
                    }
                }
                if let Some(v) = ctx.nearest(*a, *f) {
                    if self.pos[&v].contains_key(f) {
                        score_shot(*a, v, *f, *f, "miss", &mut shots);
                    }
                }
            }
        }
        if std::env::var("SILENT_AIM_DUMP").is_ok() {
            let _ = std::fs::create_dir_all("./output");
            let mut s = String::from("player,tick,kind,victim,raw_llr,log_lr\n");
            for (a, v) in &shots {
                for x in v {
                    s += &format!("{},{},{},{},{},{}\n", a, x.tick, x.kind, x.victim, x.raw, x.log_lr);
                }
            }
            let _ = std::fs::write("./output/silent_aim_shots.csv", s);
        }
        // player verdicts
        let speed = ["still", "medium", "fast", "flick"];
        let mut dets = Vec::new();
        for (a, list) in shots.iter_mut() {
            if (list.len() as i32) < min_shots {
                continue;
            }
            list.sort_by_key(|s| s.tick);
            // HARM PRINCIPLE: only shots that damaged another player can prosecute. A miss (no damage) may still
            // defend (negative evidence) but its positive evidence is scaled by miss_evidence_weight (default 0):
            // flicking at walls or at nobody is never proof of silent aim.
            let eff = |s: &Shot| -> f64 {
                if s.kind == "miss" && s.log_lr > 0.0 { s.log_lr * miss_w } else { s.log_lr }
            };
            let ex: Vec<f64> = list.iter().map(|s| eff(s).min(30.0).exp()).collect();
            let (mut g_best, mut pi_hat) = (0.0f64, 0.0f64);
            for p in &m.pi_grid {
                let s: f64 = ex.iter().map(|v| (1.0 - p + p * v).ln()).sum();
                if s > g_best {
                    g_best = s;
                    pi_hat = *p;
                }
            }
            let (sus, che) = m.thresholds(list.len());
            let che = che.max(min_cheater_g as f64);
            let verdict = if g_best >= che {
                "CHEATER (beyond reasonable doubt)"
            } else if g_best >= sus {
                "suspicious (needs manual review)"
            } else {
                "innocent"
            };
            let risk = (100.0 * g_best / che).clamp(0.0, 100.0);
            let post = |l: f64| -> f64 {
                if pi_hat <= 0.0 {
                    0.0
                } else {
                    let v = l.min(30.0).exp();
                    pi_hat * v / (1.0 - pi_hat + pi_hat * v)
                }
            };
            let mut order: Vec<usize> = (0..list.len()).collect();
            order.sort_by(|x, y| eff(&list[*y]).partial_cmp(&eff(&list[*x])).unwrap());
            let moment_json = |s: &Shot| {
                let sd = &self.ser[a];
                let base = sd.get(&s.tick.saturating_sub(3)).cloned().unwrap_or((0.0, 0.0));
                let seq: Vec<Value> = (-3i64..=3)
                    .filter_map(|k| sd.get(&((s.tick as i64 + k) as u32)))
                    .map(|q| json!([(wrap(q.0 - base.0) * 10.0).round() / 10.0, ((q.1 - base.1) * 10.0).round() / 10.0]))
                    .collect();
                json!({
                    "tick": s.tick, "kind": s.kind, "target": s.victim.to_string(),
                    "harm": if s.kind == "hit" { "damage dealt" } else { "no damage (cannot prosecute)" },
                    "log_lr": (s.log_lr * 100.0).round() / 100.0, "raw_score": (s.raw * 100.0).round() / 100.0,
                    "posterior_aimbot": (post(s.log_lr) * 1000.0).round() / 1000.0,
                    "override_deg": (s.override_deg * 10.0).round() / 10.0,
                    "trajectory_to_head_deg": (s.traj_head_deg * 10.0).round() / 10.0,
                    "lands_from_head_deg": (s.lands_head_deg * 10.0).round() / 10.0,
                    "mouse_speed": speed[s.reg],
                    "yaw_pitch_deltas_t-3..t+3": seq,
                })
            };
            let ev_for: f64 = list.iter().map(|s| eff(s).max(0.0)).sum();
            let ev_against: f64 = list.iter().map(|s| eff(s).min(0.0)).sum();
            let ignored_harmless: f64 = list.iter().filter(|s| s.kind == "miss").map(|s| s.log_lr.max(0.0) - eff(s).max(0.0)).sum();
            let top_tick = order.first().map(|i| list[*i].tick).unwrap_or(0);
            dets.push(Detection {
                tick: top_tick,
                algorithm: "silent_aim/verdict".to_string(),
                player: *a,
                data: json!({
                    "verdict": verdict,
                    "risk_percent_of_conviction": (risk * 10.0).round() / 10.0,
                    "G_player_evidence": (g_best * 100.0).round() / 100.0,
                    "estimated_aimbot_share": pi_hat,
                    "threshold_suspicious_G": (sus * 100.0).round() / 100.0,
                    "threshold_cheater_G": (che * 100.0).round() / 100.0,
                    "shots": list.len(),
                    "hits": list.iter().filter(|s| s.kind == "hit").count(),
                    "misses": list.iter().filter(|s| s.kind == "miss").count(),
                    "evidence_for": (ev_for * 10.0).round() / 10.0,
                    "ignored_evidence_from_harmless_misses": (ignored_harmless * 10.0).round() / 10.0,
                    "evidence_against": (ev_against * 10.0).round() / 10.0,
                    "top_moments": order.iter().take(5).map(|i| moment_json(&list[*i])).collect::<Vec<_>>(),
                }),
            });
            if verdict != "innocent" {
                for i in order.iter().take(max_moments as usize) {
                    let s = &list[*i];
                    if eff(s) < moment_min as f64 {
                        break;
                    }
                    dets.push(Detection {
                        tick: s.tick,
                        algorithm: "silent_aim/moment".to_string(),
                        player: *a,
                        data: moment_json(s),
                    });
                }
            }
        }
        Ok(dets)
    }
}
