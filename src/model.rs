//! JSON on disk uses the same keys as the dungeon generator and legacy saves.
use anyhow::{Context, Result};
use indexmap::IndexMap;
use serde::{Deserialize, Serialize};
use std::collections::HashSet;

#[derive(Debug, Serialize, Deserialize, PartialEq)]
pub struct State {
    pub player: Character,
    pub dungeon: Dungeon,
    pub adventure_description: Option<String>,
    pub last_action_description: Option<String>,
    pub story_context: Option<String>,
    #[serde(default)]
    pub is_adventure_completed: bool,
}

#[derive(Debug, Serialize, Deserialize, PartialEq)]
pub struct Character {
    pub name: String,
    pub race: String,
    pub cls: String,
    pub hp: i64,
    pub inventory: Vec<String>,
    pub location: String,
}

#[derive(Debug, Serialize, Deserialize, PartialEq)]
pub struct Dungeon {
    pub rooms: IndexMap<String, Room>,
}

#[derive(Debug, Serialize, Deserialize, PartialEq)]
pub struct Room {
    pub description: String,
    pub items: Vec<String>,
    pub enemies: Vec<String>,
    #[serde(default)]
    pub friendly_npcs: Vec<String>,
    pub exits: IndexMap<String, Exit>,
}

#[derive(Debug, Serialize, Deserialize, PartialEq)]
pub struct Exit {
    pub target_room: String,
    pub name: String,
    #[serde(default)]
    pub is_hidden: bool,
    #[serde(default)]
    pub is_blocked: bool,
}

#[derive(Default, Debug, Deserialize)]
#[serde(default)]
pub struct Change {
    pub player_hp_change: Option<i64>,
    pub player_location_change: Option<String>,
    pub inventory_add: Option<Vec<String>>,
    pub inventory_remove: Option<Vec<String>>,
    pub room_items_add: Option<Vec<String>>,
    pub room_items_remove: Option<Vec<String>>,
    pub room_enemies_add: Option<Vec<String>>,
    pub room_enemies_remove: Option<Vec<String>>,
    pub room_description_change: Option<String>,
    pub room_friendly_npcs_add: Option<Vec<String>>,
    pub room_friendly_npcs_remove: Option<Vec<String>>,
    pub room_exits_reveal: Option<Vec<String>>,
    pub room_exits_hide: Option<Vec<String>>,
    pub room_exits_block: Option<Vec<String>>,
    pub room_exits_unblock: Option<Vec<String>>,
    pub is_adventure_completed: Option<bool>,
    pub last_action_description: Option<String>,
    pub ignore_action: bool,
}

fn update_list(items: &mut Vec<String>, add: Option<Vec<String>>, remove: Option<Vec<String>>) {
    for name in add.unwrap_or_default() {
        if !items.contains(&name) {
            items.push(name);
        }
    }
    for name in remove.unwrap_or_default() {
        if let Some(i) = items.iter().position(|item| item == &name) {
            items.remove(i);
        }
    }
}

impl State {
    pub fn valid_map(&self) -> bool {
        let rooms = &self.dungeon.rooms;
        let mut pending = vec![self.player.location.as_str()];
        let mut seen = HashSet::new();
        while let Some(location) = pending.pop() {
            if !seen.insert(location) {
                continue;
            }
            let Some(room) = rooms.get(location) else {
                return false;
            };
            if location.trim().is_empty() {
                return false;
            }
            pending.extend(room.exits.values().map(|exit| exit.target_room.as_str()));
        }
        seen.len() == rooms.len()
    }

    pub fn apply(&mut self, change: Change) -> Result<()> {
        let description = change.last_action_description.filter(|s| !s.is_empty());
        if change.ignore_action {
            self.last_action_description =
                Some(description.unwrap_or_else(|| "Ничего не происходит.".into()));
            return Ok(());
        }
        // Validate the target and HP before changing any part of the save.
        let location = change
            .player_location_change
            .unwrap_or_else(|| self.player.location.clone());
        let room = self
            .dungeon
            .rooms
            .get_mut(&location)
            .context("Неизвестная комната")?;
        self.player.hp = self
            .player
            .hp
            .checked_add(change.player_hp_change.unwrap_or_default())
            .context("Некорректное изменение HP")?;
        self.player.location = location;
        update_list(
            &mut self.player.inventory,
            change.inventory_add,
            change.inventory_remove,
        );
        update_list(
            &mut room.items,
            change.room_items_add,
            change.room_items_remove,
        );
        update_list(
            &mut room.enemies,
            change.room_enemies_add,
            change.room_enemies_remove,
        );
        update_list(
            &mut room.friendly_npcs,
            change.room_friendly_npcs_add,
            change.room_friendly_npcs_remove,
        );
        if let Some(text) = change.room_description_change.filter(|s| !s.is_empty()) {
            room.description = text;
        }
        // The API addresses passages by their destination, not their map key.
        let mut exits = |targets: Option<Vec<String>>, edit: fn(&mut Exit)| {
            for target in targets.unwrap_or_default() {
                if let Some(exit) = room
                    .exits
                    .values_mut()
                    .find(|exit| exit.target_room == target)
                {
                    edit(exit);
                }
            }
        };
        exits(change.room_exits_reveal, |e| e.is_hidden = false);
        exits(change.room_exits_hide, |e| e.is_hidden = true);
        exits(change.room_exits_block, |e| e.is_blocked = true);
        exits(change.room_exits_unblock, |e| e.is_blocked = false);
        self.is_adventure_completed = self.player.hp <= 0
            || change
                .is_adventure_completed
                .unwrap_or(self.is_adventure_completed);
        if description.is_some() {
            self.last_action_description = description;
        }
        Ok(())
    }
}
