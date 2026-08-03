from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Dict, List, Optional, Set


@dataclass
class CoC7Attributes:
    str_: int
    con: int
    dex: int
    app: int
    pow: int
    siz: int
    int_: int
    edu: int

    def validate(self) -> None:
        for label, value in {
            "STR": self.str_,
            "CON": self.con,
            "DEX": self.dex,
            "APP": self.app,
            "POW": self.pow,
            "SIZ": self.siz,
            "INT": self.int_,
            "EDU": self.edu,
        }.items():
            if not (1 <= value <= 99):
                raise ValueError(f"{label} must be in [1, 99], got {value}")


@dataclass
class CharacterStatus:
    hp: int
    mp: int
    san: int
    luck: int
    location_id: str
    temporary_conditions: List[str] = field(default_factory=list)

    def validate(self) -> None:
        if self.hp < 0:
            raise ValueError("HP must be >= 0")
        if self.mp < 0:
            raise ValueError("MP must be >= 0")
        if not (0 <= self.san <= 99):
            raise ValueError("SAN must be in [0, 99]")
        if not (0 <= self.luck <= 99):
            raise ValueError("Luck must be in [0, 99]")
        if not self.location_id:
            raise ValueError("location_id is required")


@dataclass
class InvestigatorCard:
    player_id: str
    investigator_name: str
    occupation: str
    age: int
    attributes: CoC7Attributes
    skills: Dict[str, int]
    status: CharacterStatus
    inventory: List[str] = field(default_factory=list)
    notes: str = ""
    gender: str = ""

    def validate(self) -> None:
        if not self.player_id:
            raise ValueError("player_id is required")
        if not self.investigator_name:
            raise ValueError("investigator_name is required")
        if self.age <= 0:
            raise ValueError("age must be positive")
        self.attributes.validate()
        self.status.validate()
        for skill_name, skill_value in self.skills.items():
            if not skill_name:
                raise ValueError("skill name cannot be empty")
            if not (0 <= skill_value <= 99):
                raise ValueError(f"skill {skill_name} must be in [0, 99], got {skill_value}")


@dataclass
class StoryTransition:
    target_node_id: str
    trigger_keywords: List[str]
    require_success: bool = False
    required_flags: List[str] = field(default_factory=list)
    set_flags: List[str] = field(default_factory=list)
    continuity_updates: Dict[str, str] = field(default_factory=dict)
    apply_on_arrival: bool = False
    allow_without_check: bool = False


@dataclass
class StoryNode:
    node_id: str
    title: str
    summary: str
    location_id: str
    objectives: List[str]
    allowed_actions: List[str]
    transitions: List[StoryTransition] = field(default_factory=list)


@dataclass
class MapLocation:
    location_id: str
    name: str
    description: str
    connected_locations: List[str] = field(default_factory=list)
    arrival_description: str = ""


@dataclass
class NPCProfile:
    npc_id: str
    name: str
    location_id: str
    status: str
    public_label: str = ""
    hit_points: int = 10
    relation_to_players: Dict[str, int] = field(default_factory=dict)
    motivation: str = ""
    conversation_facts: List[str] = field(default_factory=list)
    available_from_day: int = 1
    available_until_day: Optional[int] = None
    presence_required_flags: List[str] = field(default_factory=list)
    presence_forbidden_flags: List[str] = field(default_factory=list)

    def is_present(self, day_count: int, flags: Set[str]) -> bool:
        if day_count < self.available_from_day:
            return False
        if self.available_until_day is not None and day_count > self.available_until_day:
            return False
        if self.presence_required_flags and not set(self.presence_required_flags).issubset(flags):
            return False
        if self.presence_forbidden_flags and set(self.presence_forbidden_flags).intersection(flags):
            return False
        return self.hit_points > 0


@dataclass
class ClueDefinition:
    clue_id: str
    title: str
    description: str
    keywords: List[str]
    player_description: str = ""
    node_id: Optional[str] = None
    location_id: Optional[str] = None
    require_skill: Optional[str] = None
    alternative_skills: List[str] = field(default_factory=list)
    require_success: bool = False
    san_impact: int = 0
    required_flags: List[str] = field(default_factory=list)
    required_keywords_any: List[str] = field(default_factory=list)

    @property
    def public_description(self) -> str:
        return self.player_description.strip() or self.description


@dataclass
class AdventureModule:
    module_id: str
    title: str
    setting_summary: str
    world_boundaries: List[str]
    global_rules: List[str]
    start_node_id: str
    locations: Dict[str, MapLocation]
    story_nodes: Dict[str, StoryNode]
    npcs: Dict[str, NPCProfile]
    clues: Dict[str, ClueDefinition] = field(default_factory=dict)
    initial_clue_ids: List[str] = field(default_factory=list)
    source_reference: Dict[str, object] = field(default_factory=dict)
    canonical_facts: List[str] = field(default_factory=list)
    location_aliases: Dict[str, List[str]] = field(default_factory=dict)
    location_node_map: Dict[str, str] = field(default_factory=dict)
    action_rules: List[Dict[str, object]] = field(default_factory=list)
    environment_target_keywords: List[str] = field(default_factory=list)
    narrative_constraints: List[Dict[str, object]] = field(default_factory=list)
    optional_mechanics: Dict[str, object] = field(default_factory=dict)


@dataclass
class ActionRecord:
    turn: int
    player_id: str
    action_text: str
    location_id: str
    story_node_id: str
    dice_roll: Optional[int]
    check_skill: Optional[str]
    check_success: Optional[bool]
    san_loss: int
    discovered_clues: List[str]
    kp_response: str


@dataclass
class SessionState:
    module_id: str
    current_node_id: str
    current_location_id: str
    turn: int = 1
    day_count: int = 1
    doom_clock: int = 0
    # Legacy persistence fields for modules that opt into the optional Doom Clock.
    doom_max: int = 0
    hint_enabled: bool = True
    fail_forward_enabled: bool = True
    flags: Set[str] = field(default_factory=set)
    discovered_clues: Set[str] = field(default_factory=set)
    players: Dict[str, InvestigatorCard] = field(default_factory=dict)
    npcs: Dict[str, NPCProfile] = field(default_factory=dict)
    history: List[ActionRecord] = field(default_factory=list)
    gm_notes: List[str] = field(default_factory=list)
    skill_growth_marks: Dict[str, List[str]] = field(default_factory=dict)
    san_loss_today: Dict[str, int] = field(default_factory=dict)
    san_day_start: Dict[str, int] = field(default_factory=dict)
    stall_rounds: Dict[str, int] = field(default_factory=dict)
    same_location_rounds: Dict[str, int] = field(default_factory=dict)
    last_location_by_player: Dict[str, str] = field(default_factory=dict)
    last_failed_skill: Dict[str, str] = field(default_factory=dict)
    same_skill_fail_streak: Dict[str, int] = field(default_factory=dict)
    hint_trigger_count: Dict[str, int] = field(default_factory=dict)
    doom_delta_window: Dict[str, List[int]] = field(default_factory=dict)
    continuity_facts: Dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> Dict:
        data = asdict(self)
        data["flags"] = sorted(list(self.flags))
        data["discovered_clues"] = sorted(list(self.discovered_clues))
        data["skill_growth_marks"] = {
            str(player_id): sorted(list({str(skill) for skill in skills}))
            for player_id, skills in dict(self.skill_growth_marks).items()
        }
        data["san_loss_today"] = {str(player_id): int(value) for player_id, value in dict(self.san_loss_today).items()}
        data["san_day_start"] = {str(player_id): int(value) for player_id, value in dict(self.san_day_start).items()}
        data["stall_rounds"] = {str(player_id): int(value) for player_id, value in dict(self.stall_rounds).items()}
        data["same_location_rounds"] = {
            str(player_id): int(value) for player_id, value in dict(self.same_location_rounds).items()
        }
        data["last_location_by_player"] = {
            str(player_id): str(value) for player_id, value in dict(self.last_location_by_player).items()
        }
        data["last_failed_skill"] = {
            str(player_id): str(value) for player_id, value in dict(self.last_failed_skill).items()
        }
        data["same_skill_fail_streak"] = {
            str(player_id): int(value) for player_id, value in dict(self.same_skill_fail_streak).items()
        }
        data["hint_trigger_count"] = {
            str(player_id): int(value) for player_id, value in dict(self.hint_trigger_count).items()
        }
        data["doom_delta_window"] = {
            str(player_id): [int(x) for x in list(values)]
            for player_id, values in dict(self.doom_delta_window).items()
        }
        data["continuity_facts"] = {
            str(key): str(value) for key, value in dict(self.continuity_facts).items()
        }
        return data
