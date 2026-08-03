from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Iterable, List, Set

from .models import (
    AdventureModule,
    CharacterStatus,
    ClueDefinition,
    CoC7Attributes,
    InvestigatorCard,
    MapLocation,
    NPCProfile,
    StoryNode,
    StoryTransition,
)


class ModuleFormatError(ValueError):
    pass


def _require_keys(data: Dict[str, Any], keys: Iterable[str], context: str) -> None:
    missing = [k for k in keys if k not in data]
    if missing:
        raise ModuleFormatError(f"{context} missing keys: {', '.join(missing)}")


def load_json(path: str | Path) -> Any:
    with Path(path).open("r", encoding="utf-8-sig") as f:
        return json.load(f)


def load_module(path: str | Path) -> AdventureModule:
    raw = load_json(path)
    if not isinstance(raw, dict):
        raise ModuleFormatError("module file must be a JSON object")

    _require_keys(
        raw,
        [
            "module_id",
            "title",
            "setting_summary",
            "world_boundaries",
            "global_rules",
            "start_node_id",
            "locations",
            "story_nodes",
            "npcs",
        ],
        "module",
    )

    locations: Dict[str, MapLocation] = {}
    for item in raw["locations"]:
        _require_keys(item, ["location_id", "name", "description"], "location")
        location = MapLocation(
            location_id=item["location_id"],
            name=item["name"],
            description=item["description"],
            connected_locations=list(item.get("connected_locations", [])),
            arrival_description=str(item.get("arrival_description", "")),
        )
        if location.location_id in locations:
            raise ModuleFormatError(f"duplicate location_id: {location.location_id}")
        locations[location.location_id] = location

    story_nodes: Dict[str, StoryNode] = {}
    for item in raw["story_nodes"]:
        _require_keys(item, ["node_id", "title", "summary", "location_id", "objectives", "allowed_actions"], "story_node")
        transitions: List[StoryTransition] = []
        for tr in item.get("transitions", []):
            _require_keys(tr, ["target_node_id", "trigger_keywords"], "story_transition")
            transitions.append(
                StoryTransition(
                    target_node_id=tr["target_node_id"],
                    trigger_keywords=list(tr["trigger_keywords"]),
                    require_success=bool(tr.get("require_success", False)),
                    required_flags=list(tr.get("required_flags", [])),
                    set_flags=list(tr.get("set_flags", [])),
                    continuity_updates={str(k): str(v) for k, v in dict(tr.get("continuity_updates", {})).items()},
                    apply_on_arrival=bool(tr.get("apply_on_arrival", False)),
                    allow_without_check=bool(tr.get("allow_without_check", False)),
                )
            )

        node = StoryNode(
            node_id=item["node_id"],
            title=item["title"],
            summary=item["summary"],
            location_id=item["location_id"],
            objectives=list(item["objectives"]),
            allowed_actions=list(item["allowed_actions"]),
            transitions=transitions,
        )
        if node.node_id in story_nodes:
            raise ModuleFormatError(f"duplicate node_id: {node.node_id}")
        story_nodes[node.node_id] = node

    npcs: Dict[str, NPCProfile] = {}
    for item in raw["npcs"]:
        _require_keys(item, ["npc_id", "name", "location_id", "status"], "npc")
        npc = NPCProfile(
            npc_id=item["npc_id"],
            name=item["name"],
            location_id=item["location_id"],
            status=item["status"],
            public_label=str(item.get("public_label", "")),
            hit_points=int(item.get("hit_points", 10)),
            relation_to_players=dict(item.get("relation_to_players", {})),
            motivation=str(item.get("motivation", "")),
            conversation_facts=[str(fact) for fact in item.get("conversation_facts", [])],
            available_from_day=max(1, int(item.get("available_from_day", 1))),
            available_until_day=(int(item["available_until_day"]) if item.get("available_until_day") is not None else None),
            presence_required_flags=[str(flag) for flag in item.get("presence_required_flags", [])],
            presence_forbidden_flags=[str(flag) for flag in item.get("presence_forbidden_flags", [])],
        )
        if npc.npc_id in npcs:
            raise ModuleFormatError(f"duplicate npc_id: {npc.npc_id}")
        npcs[npc.npc_id] = npc

    clues: Dict[str, ClueDefinition] = {}
    for item in raw.get("clues", []):
        _require_keys(item, ["clue_id", "title", "description", "keywords"], "clue")
        clue = ClueDefinition(
            clue_id=str(item["clue_id"]),
            title=str(item["title"]),
            description=str(item["description"]),
            keywords=list(item["keywords"]),
            player_description=str(item.get("player_description", "")),
            node_id=str(item["node_id"]) if item.get("node_id") else None,
            location_id=str(item["location_id"]) if item.get("location_id") else None,
            require_skill=str(item["require_skill"]) if item.get("require_skill") else None,
            alternative_skills=[str(skill) for skill in item.get("alternative_skills", [])],
            require_success=bool(item.get("require_success", False)),
            san_impact=int(item.get("san_impact", 0)),
            required_flags=[str(flag) for flag in item.get("required_flags", [])],
            required_keywords_any=[str(keyword) for keyword in item.get("required_keywords_any", [])],
        )
        if clue.clue_id in clues:
            raise ModuleFormatError(f"duplicate clue_id: {clue.clue_id}")
        clues[clue.clue_id] = clue

    module = AdventureModule(
        module_id=raw["module_id"],
        title=raw["title"],
        setting_summary=raw["setting_summary"],
        world_boundaries=list(raw["world_boundaries"]),
        global_rules=list(raw["global_rules"]),
        start_node_id=raw["start_node_id"],
        locations=locations,
        story_nodes=story_nodes,
        npcs=npcs,
        clues=clues,
        initial_clue_ids=[str(item) for item in raw.get("initial_clue_ids", [])],
        source_reference=dict(raw.get("source_reference", {})),
        canonical_facts=[str(item) for item in raw.get("canonical_facts", [])],
        location_aliases={
            str(location_id): [str(alias) for alias in aliases]
            for location_id, aliases in dict(raw.get("location_aliases", {})).items()
        },
        location_node_map={str(k): str(v) for k, v in dict(raw.get("location_node_map", {})).items()},
        action_rules=[dict(item) for item in raw.get("action_rules", [])],
        environment_target_keywords=[str(item) for item in raw.get("environment_target_keywords", [])],
        narrative_constraints=[dict(item) for item in raw.get("narrative_constraints", [])],
        optional_mechanics=dict(raw.get("optional_mechanics", {})),
    )

    _validate_module(module)
    return module


def _validate_module(module: AdventureModule) -> None:
    if module.start_node_id not in module.story_nodes:
        raise ModuleFormatError(f"start_node_id {module.start_node_id} not in story_nodes")

    for node in module.story_nodes.values():
        if node.location_id not in module.locations:
            raise ModuleFormatError(f"story node {node.node_id} points to unknown location {node.location_id}")
        for tr in node.transitions:
            if tr.target_node_id not in module.story_nodes:
                raise ModuleFormatError(f"transition target {tr.target_node_id} missing")

    for npc in module.npcs.values():
        if npc.location_id not in module.locations:
            raise ModuleFormatError(f"npc {npc.npc_id} points to unknown location {npc.location_id}")

    for clue in module.clues.values():
        if clue.node_id and clue.node_id not in module.story_nodes:
            raise ModuleFormatError(f"clue {clue.clue_id} points to unknown node {clue.node_id}")
        if clue.location_id and clue.location_id not in module.locations:
            raise ModuleFormatError(f"clue {clue.clue_id} points to unknown location {clue.location_id}")

    for clue_id in module.initial_clue_ids:
        if clue_id not in module.clues:
            raise ModuleFormatError(f"initial clue missing: {clue_id}")

    for rule in module.narrative_constraints:
        if not str(rule.get("constraint_id", "")).strip():
            raise ModuleFormatError("narrative constraint missing constraint_id")
        if not list(rule.get("forbidden_patterns", [])):
            raise ModuleFormatError(
                f"narrative constraint {rule.get('constraint_id')} missing forbidden_patterns"
            )

    doom = module.optional_mechanics.get("doom_clock")
    if doom is not None:
        if not isinstance(doom, dict):
            raise ModuleFormatError("optional_mechanics.doom_clock must be an object")
        if bool(doom.get("enabled", True)) and int(doom.get("max", 0)) <= 0:
            raise ModuleFormatError("enabled doom_clock requires max > 0")


def load_character_card(path: str | Path, player_id: str | None = None) -> InvestigatorCard:
    raw = load_json(path)
    if not isinstance(raw, dict):
        raise ModuleFormatError("character card must be a JSON object")

    _require_keys(raw, ["investigator_name", "occupation", "age", "attributes", "skills", "status"], "character")

    attributes_raw = raw["attributes"]
    status_raw = raw["status"]

    attributes = CoC7Attributes(
        str_=int(attributes_raw["STR"]),
        con=int(attributes_raw["CON"]),
        dex=int(attributes_raw["DEX"]),
        app=int(attributes_raw["APP"]),
        pow=int(attributes_raw["POW"]),
        siz=int(attributes_raw["SIZ"]),
        int_=int(attributes_raw["INT"]),
        edu=int(attributes_raw["EDU"]),
    )
    status = CharacterStatus(
        hp=int(status_raw["hp"]),
        mp=int(status_raw["mp"]),
        san=int(status_raw["san"]),
        luck=int(status_raw["luck"]),
        location_id=str(status_raw["location_id"]),
        temporary_conditions=list(status_raw.get("temporary_conditions", [])),
    )

    skills = {str(k): int(v) for k, v in dict(raw["skills"]).items()}
    skills.setdefault("克苏鲁神话", 0)
    card = InvestigatorCard(
        player_id=player_id or str(raw.get("player_id") or "unknown_player"),
        investigator_name=str(raw["investigator_name"]),
        occupation=str(raw["occupation"]),
        age=int(raw["age"]),
        attributes=attributes,
        skills=skills,
        status=status,
        inventory=list(raw.get("inventory", [])),
        notes=str(raw.get("notes", "")),
        gender=str(raw.get("gender", "")),
    )
    card.validate()
    return card


def lint_module(path: str | Path) -> List[str]:
    module = load_module(path)
    warnings: List[str] = []

    if len(module.story_nodes) < 2:
        warnings.append("故事节点数量过少，建议至少 2 个节点。")
    if len(module.locations) < 2:
        warnings.append("地图地点数量过少，建议至少 2 个地点。")

    # Reachability check.
    reachable: Set[str] = set()
    queue: List[str] = [module.start_node_id]
    while queue:
        current = queue.pop(0)
        if current in reachable:
            continue
        reachable.add(current)
        node = module.story_nodes[current]
        for tr in node.transitions:
            if tr.target_node_id not in reachable:
                queue.append(tr.target_node_id)
    for node_id in module.story_nodes.keys():
        if node_id not in reachable:
            warnings.append(f"节点不可达: {node_id}")

    # Location connectivity check.
    for loc in module.locations.values():
        if not loc.connected_locations:
            warnings.append(f"地点无连接: {loc.location_id}")
        for target in loc.connected_locations:
            if target not in module.locations:
                warnings.append(f"地点连接指向不存在: {loc.location_id} -> {target}")

    # Node consistency checks.
    for node in module.story_nodes.values():
        if not node.allowed_actions:
            warnings.append(f"节点未配置 allowed_actions: {node.node_id}")
        if not node.objectives:
            warnings.append(f"节点未配置 objectives: {node.node_id}")
        if not node.transitions:
            warnings.append(f"节点无转场（请确认是否为终局）: {node.node_id}")

    # NPC relation sanity.
    for npc in module.npcs.values():
        if npc.hit_points < 0:
            warnings.append(f"NPC HP 为负值: {npc.npc_id}")

    # Clue quality checks.
    for clue in module.clues.values():
        if not clue.keywords:
            warnings.append(f"线索关键词为空: {clue.clue_id}")
        if clue.require_success and not clue.require_skill:
            warnings.append(f"线索要求成功但未指定技能: {clue.clue_id}")

    return warnings


def module_quality_report(path: str | Path) -> Dict[str, Any]:
    """Return an import-ready quality gate without hiding parse failures."""
    try:
        module = load_module(path)
    except Exception as exc:
        return {
            "ok": False,
            "errors": [str(exc)],
            "warnings": [],
            "metrics": {},
        }

    warnings = lint_module(path)
    terminal_nodes = [node.node_id for node in module.story_nodes.values() if not node.transitions]
    transition_count = sum(len(node.transitions) for node in module.story_nodes.values())
    progression_clues = [clue.clue_id for clue in module.clues.values() if clue.node_id]
    errors: List[str] = []
    if not module.world_boundaries:
        errors.append("缺少 world_boundaries，AI KP 无法执行世界观约束。")
    if not module.global_rules:
        errors.append("缺少 global_rules，AI KP 无法执行模组规则约束。")
    if not terminal_nodes:
        errors.append("没有终局节点，故事无法形成可结束的路径。")
    if transition_count == 0 and len(module.story_nodes) > 1:
        errors.append("多个故事节点之间没有转场，模组不可推进。")

    return {
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "metrics": {
            "locations": len(module.locations),
            "story_nodes": len(module.story_nodes),
            "transitions": transition_count,
            "terminal_nodes": terminal_nodes,
            "npcs": len(module.npcs),
            "clues": len(module.clues),
            "progression_clues": len(progression_clues),
        },
    }
