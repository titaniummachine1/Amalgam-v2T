// Dumps projectile entities to ./output/projectiles.csv: one row the first time each projectile entity is seen
// (its spawn snapshot), with every networked prop, plus the owner's view angles / origin on that tick.
// Used to reverse engineer the view angle that launched the projectile (perfect-silent detection).
//   tick,entity,class,owner_id64,owner_yaw,owner_pitch,owner_x,owner_y,owner_z,props
use std::collections::{HashMap, HashSet};
use std::fs::File;
use std::io::Write;

use anyhow::Error;
use steamid_ng::SteamID;
use tf_demo_parser::demo::data::DemoTick;
use tf_demo_parser::demo::message::Message;
use tf_demo_parser::{MessageType, ParserState};

use crate::base::cheat_analyser_base::CheatAnalyserState;
use crate::lib::algorithm::{CheatAlgorithm, Detection};

#[derive(Default)]
pub struct ProjectilesToCSV {
    seen: HashSet<u32>,
    rows: Vec<(u32, u32, String, String, String)>, // spawn tick, entity, class, views, props
    removed: HashMap<usize, u32>,                  // row index -> tick the entity was deleted (explosion / impact)
    live: HashMap<u32, usize>,                     // entity index -> row index of the live projectile
    pending: Vec<(u32, u32, String, String)>, // tick, entity, class, props (owner resolved on the next tick)
}

impl ProjectilesToCSV {
    pub fn new() -> Self {
        <ProjectilesToCSV as Default>::default()
    }
}

impl<'a> CheatAlgorithm<'a> for ProjectilesToCSV {
    fn default(&self) -> bool {
        false
    }
    fn algorithm_name(&self) -> &str {
        "projectiles_to_csv"
    }
    fn handled_messages(&self) -> Result<Vec<MessageType>, bool> {
        Ok(vec![MessageType::PacketEntities])
    }
    fn on_message(&mut self, message: &Message, _state: &CheatAnalyserState, ps: &ParserState, tick: DemoTick) -> Result<Vec<Detection>, Error> {
        if let Message::PacketEntities(pe) = message {
            for id in &pe.removed_entities {
                let e = u32::from(*id);
                self.seen.remove(&e);
                if let Some(row) = self.live.remove(&e) {
                    self.removed.insert(row, u32::from(tick));
                }
                // still pending (deleted before the owner was attached): mark through the pending list
                for p in self.pending.iter_mut() {
                    if p.1 == e && !p.3.contains("REMOVED@") {
                        p.3.push_str(&format!(" | REMOVED@={}", u32::from(tick)));
                    }
                }
            }
            for ent in &pe.entities {
                use tf_demo_parser::demo::message::packetentities::UpdateType;
                let idx = u32::from(ent.entity_index);
                if matches!(ent.update_type, UpdateType::Delete | UpdateType::Leave) {
                    // SourceTV signals the explosion / impact as a delete of the projectile entity
                    self.seen.remove(&idx);
                    if let Some(row) = self.live.remove(&idx) {
                        self.removed.entry(row).or_insert(u32::from(tick));
                    }
                    for p in self.pending.iter_mut() {
                        if p.1 == idx && !p.3.contains("REMOVED@") {
                            p.3.push_str(&format!(" | REMOVED@={}", u32::from(tick)));
                        }
                    }
                    continue;
                }
                let class = ps.server_classes[usize::from(ent.server_class)].name.to_string();
                if !class.contains("Projectile") {
                    continue;
                }
                if matches!(ent.update_type, UpdateType::Enter) {
                    self.seen.remove(&idx); // a fresh projectile re-using the index
                    if let Some(row) = self.live.remove(&idx) {
                        self.removed.entry(row).or_insert(u32::from(tick));
                    }
                }
                if !self.seen.insert(idx) {
                    continue;
                }
                const CANDS: [(&str, &str); 22] = [
                    ("DT_TFBaseRocket", "m_vInitialVelocity"), ("DT_TFBaseRocket", "m_vecOrigin"), ("DT_TFBaseRocket", "m_angRotation"),
                    ("DT_TFBaseRocket", "m_hLauncher"), ("DT_TFBaseRocket", "m_iDeflected"),
                    ("DT_BaseEntity", "m_vecOrigin"), ("DT_BaseEntity", "m_angRotation"), ("DT_BaseEntity", "m_hOwnerEntity"),
                    ("DT_BaseEntity", "m_iTeamNum"),
                    ("DT_TFBaseProjectile", "m_vInitialVelocity"), ("DT_TFBaseProjectile", "m_hLauncher"),
                    ("DT_TFWeaponBaseGrenadeProj", "m_vInitialVelocity"), ("DT_TFWeaponBaseGrenadeProj", "m_vecOrigin"),
                    ("DT_TFWeaponBaseGrenadeProj", "m_angRotation"), ("DT_TFWeaponBaseGrenadeProj", "m_hLauncher"),
                    ("DT_TFWeaponBaseGrenadeProj", "m_bCritical"), ("DT_TFWeaponBaseGrenadeProj", "m_iDeflected"),
                    ("DT_BaseGrenade", "m_hThrower"), ("DT_BaseGrenade", "m_vecVelocity"), ("DT_TFProjectile_Pipebomb", "m_iType"),
                    ("DT_TFProjectile_Rocket", "m_bCritical"), ("DT_TFBaseRocket", "m_vecVelocity"),
                ];
                let all: Vec<tf_demo_parser::demo::sendprop::SendProp> =
                    ent.get_baseline_props(ps).iter().cloned().chain(ent.props.iter().cloned()).collect();
                let mut props: Vec<String> = Vec::new();
                for (t, n) in CANDS.iter() {
                    let id = tf_demo_parser::demo::sendprop::SendPropIdentifier::new(t, n);
                    if let Some(p) = all.iter().rev().find(|p| p.identifier == id) {
                        props.push(format!("{}.{}={}", t, n, p.value));
                    }
                }
                self.pending.push((u32::from(tick), idx, class, props.join(" | ").replace(',', ";")));
            }
        }
        Ok(vec![])
    }
    fn on_tick(&mut self, state: &CheatAnalyserState, _: &ParserState) -> Result<Vec<Detection>, Error> {
        // attach every player's view on this tick; owner is matched later from the props (m_hOwnerEntity / thrower)
        let mut views: HashMap<u32, String> = HashMap::new();
        for p in state.players.iter() {
            if let Some(info) = p.info.as_ref() {
                let id = SteamID::from_steam3(&info.steam_id).map(u64::from).unwrap_or(0);
                views.insert(
                    u32::from(p.entity_id()),
                    format!("{};{};{};{};{};{};{:?};{}", id, p.view_angle, p.pitch_angle, p.position.x, p.position.y, p.position.z, p.class, p.flags),
                );
            }
        }
        for (t, idx, class, props) in self.pending.drain(..) {
            let all: Vec<String> = views.iter().map(|(e, v)| format!("{}:{}", e, v)).collect();
            let row = self.rows.len();
            if let Some(r) = props.split("REMOVED@=").nth(1) {
                if let Ok(rt) = r.trim().parse::<u32>() {
                    self.removed.insert(row, rt);
                }
            } else {
                self.live.insert(idx, row);
            }
            self.rows.push((t, idx, class, all.join(" "), props));
        }
        Ok(vec![])
    }
    fn finish(&mut self) -> Result<Vec<Detection>, Error> {
        std::fs::create_dir_all("./output")?;
        let mut f = File::create("./output/projectiles.csv")?;
        writeln!(f, "tick,entity,class,removed_tick,player_views(ent:id64;yaw;pitch;x;y;z;class;flags),props")?;
        for (i, (t, idx, class, views, props)) in self.rows.iter().enumerate() {
            let rm = self.removed.get(&i).map(|x| x.to_string()).unwrap_or_default();
            writeln!(f, "{},{},{},{},{},{}", t, idx, class, rm, views, props)?;
        }
        Ok(vec![])
    }
}
