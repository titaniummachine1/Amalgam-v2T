// Dumps combat events to ./output/events.csv so view-angle anomaly work can line damage and
// shots up against the per-tick angles from viewangles_to_csv.
//   tick,kind,actor,target,value,extra
//   hurt : actor=attacker id64, target=victim id64, value=damage, extra=weapon_id
//   fire : actor=shooter id64 (from CTEFireBullets / CTEPlayerAnimEvent, same trick as JankGuard)
//   spawn: actor=player id64
//   tele : actor=player id64
use std::fs::File;
use std::io::Write;

use anyhow::Error;
use tf_demo_parser::demo::gamevent::GameEvent;
use tf_demo_parser::demo::message::{gameevent::GameEventMessage, Message};
use tf_demo_parser::demo::data::DemoTick;
use tf_demo_parser::demo::sendprop::SendPropIdentifier;
use tf_demo_parser::{MessageType, ParserState};

use crate::base::cheat_analyser_base::CheatAnalyserState;
use crate::lib::algorithm::{CheatAlgorithm, Detection};

#[derive(Default)]
pub struct EventsToCSV {
    rows: Vec<String>,
}

impl EventsToCSV {
    pub fn new() -> Self {
        <EventsToCSV as Default>::default()
    }
}

impl<'a> CheatAlgorithm<'a> for EventsToCSV {
    fn default(&self) -> bool {
        false
    }

    fn algorithm_name(&self) -> &str {
        "events_to_csv"
    }

    fn handled_messages(&self) -> Result<Vec<MessageType>, bool> {
        Ok(vec![MessageType::GameEvent, MessageType::TempEntities])
    }

    fn on_message(
        &mut self,
        message: &Message,
        state: &CheatAnalyserState,
        parser_state: &ParserState,
        tick: DemoTick,
    ) -> Result<Vec<Detection>, Error> {
        let t = u32::from(tick);
        match message {
            Message::GameEvent(GameEventMessage { event, .. }) => match event {
                GameEvent::PlayerHurt(h) => {
                    let a = state.get_id64_from_userid(h.attacker.into()).unwrap_or(0);
                    let v = state.get_id64_from_userid(h.user_id.into()).unwrap_or(0);
                    self.rows.push(format!("{},hurt,{},{},{},{}", t, a, v, h.damage_amount, h.weapon_id));
                }
                GameEvent::PlayerSpawn(s) => {
                    let a = state.get_id64_from_userid(s.user_id.into()).unwrap_or(0);
                    self.rows.push(format!("{},spawn,{},0,0,0", t, a));
                }
                GameEvent::PlayerTeleported(s) => {
                    let a = state.get_id64_from_userid(s.user_id.into()).unwrap_or(0);
                    self.rows.push(format!("{},tele,{},0,0,0", t, a));
                }
                _ => {}
            },
            Message::TempEntities(msg) => {
                for event in &msg.events {
                    let class = &parser_state.server_classes[usize::from(event.class_id)].name;
                    if matches!(class.as_str(), "CTEFireBullets" | "CTEPlayerAnimEvent") {
                        const BULLETS_PLAYER: SendPropIdentifier =
                            SendPropIdentifier::new("DT_TEFireBullets", "m_iPlayer");
                        const ANIM_PLAYER: SendPropIdentifier =
                            SendPropIdentifier::new("DT_TEPlayerAnimEvent", "m_hPlayer");
                        if let Some(prop) = event
                            .props
                            .iter()
                            .find(|p| matches!(p.identifier, BULLETS_PLAYER | ANIM_PLAYER))
                        {
                            if let Some(id64) = i64::try_from(&prop.value)
                                .ok()
                                .and_then(|id| id.try_into().ok())
                                .map(|id| crate::util::helpers::handle_to_entid(id))
                                .and_then(|id| state.entid_to_userid.get(&id))
                                .and_then(|uid| state.userid_to_id64.get(uid))
                            {
                                self.rows.push(format!("{},fire,{},0,0,0", t, id64));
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
        std::fs::create_dir_all("./output")?;
        let mut f = File::create("./output/events.csv")?;
        writeln!(f, "tick,kind,actor,target,value,extra")?;
        for r in &self.rows {
            writeln!(f, "{}", r)?;
        }
        Ok(vec![])
    }
}
