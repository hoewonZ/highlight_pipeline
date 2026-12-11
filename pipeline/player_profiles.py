"""Named export-specific player rosters, kept apart from the legacy global roster."""

import os
from pathlib import Path

from pipeline.common import read_json, write_json
from pipeline.player_settings import SETTINGS_PATH as LEGACY_PATH, _validate, load_player_settings
from pipeline.resource_locks import resource_lock


SLOT_COUNT = 10
PROFILE_PATH = Path(os.environ.get("HIGHLIGHT_SETTINGS_FILE") or LEGACY_PATH).with_name(".player_profiles.json")


def load_profiles():
    try:
        profiles = read_json(PROFILE_PATH, encoding="utf-8-sig")
    except FileNotFoundError:
        legacy = load_player_settings()
        if legacy["players"] or legacy["expression_directory"]:
            return {"1": {"name": "原有玩家配置", **legacy}}
        return {}
    if not isinstance(profiles, dict):
        raise ValueError("玩家配置列表格式无效。")
    return profiles


def get_profile(slot, profiles=None):
    profiles = load_profiles() if profiles is None else profiles
    return profiles.get(str(slot), {"name": f"配置 {slot}", "players": [], "expression_directory": ""})


def save_profile(slot, profile, *, expected):
    slot = int(slot)
    if not 1 <= slot <= SLOT_COUNT:
        raise ValueError("玩家配置编号须在 1 至 10 之间。")
    name = profile["name"].strip()
    if not name or len(name) > 60:
        raise ValueError("请输入 1 至 60 个字符的配置名称。")
    data = _validate(profile)
    if len({player["name"].casefold() for player in data["players"]}) != len(data["players"]):
        raise ValueError("同一套配置中不能有同名玩家。")

    def absolute(path):
        return str(Path(path).expanduser().resolve()) if path else ""

    data["expression_directory"] = absolute(data["expression_directory"])
    for player, raw in zip(data["players"], profile["players"], strict=True):
        player["expression_directory"] = absolute(player["expression_directory"])
        player["companion_expression_directory"] = absolute(raw.get("companion_expression_directory", "").strip())
    with resource_lock("player-profiles:" + os.path.normcase(str(PROFILE_PATH.resolve()))):
        profiles = load_profiles()
        if get_profile(slot, profiles) != expected:
            raise ValueError("这套配置已在其他窗口修改，请重新打开后再编辑。")
        profiles[str(slot)] = {"name": name, **data}
        write_json(PROFILE_PATH, profiles)


def export_profile(slot):
    if not slot:
        return None
    profile = load_profiles().get(str(slot))
    if not profile or not (profile["players"] or profile["expression_directory"]):
        raise ValueError("所选玩家配置没有表情设置，请先编辑该配置。")
    return profile


def profile_directories(profile, player_name):
    if not profile:
        return "", ""
    name = (player_name or "").strip().casefold()
    matched = next((item for item in profile["players"] if item["name"].casefold() == name), {})
    return (matched.get("expression_directory") or profile["expression_directory"],
            matched.get("companion_expression_directory") or "")


DEFAULT_PROFILE_PATH = PROFILE_PATH.with_name(".default_player_profile.json")


def default_profile_slot():
    try:
        slot = str(read_json(DEFAULT_PROFILE_PATH, encoding="utf-8-sig").get("slot", ""))
    except FileNotFoundError:
        slot = ""
    profiles = load_profiles()
    return slot if slot in profiles else next(iter(profiles), "")


def set_default_profile(slot):
    slot = str(slot)
    with resource_lock("player-profiles:" + os.path.normcase(str(PROFILE_PATH.resolve()))):
        profiles = load_profiles()
        if slot not in profiles:
            raise ValueError("请先保存所选玩家配置。")
        write_json(PROFILE_PATH, profiles)
        write_json(DEFAULT_PROFILE_PATH, {"slot": slot})


def selected_profile(slot=None):
    profiles = load_profiles()
    slot = str(slot) if slot else default_profile_slot()
    if slot and slot not in profiles:
        raise ValueError("所选玩家配置不存在。")
    return profiles.get(slot, {"players": [], "expression_directory": ""})
