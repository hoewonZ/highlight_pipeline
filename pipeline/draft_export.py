"""Headless adapter between the Windows export dialog and the Jianying builder."""

import base64
from contextlib import redirect_stdout
from io import BytesIO
import json
import math
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
import subprocess
import sys
import tempfile

from pipeline import build_jianying as builder
from pipeline.common import read_json, write_json
from pipeline.jianying_runtime import (SETTINGS, USER_DRAFTS, ensure_jianying_closed,
                                       generation_error_guidance, same_draft_folder)
from pipeline.player_profiles import export_profile, load_profiles, profile_directories, selected_profile
from pipeline.player_settings import expression_directory, load_player_settings
from pipeline.resource_locks import resource_lock


# A single schema drives the native export form and the shared default settings.
FIELDS = [
    ("draft_root", "剪映草稿目录", "directory", str(USER_DRAFTS)),
    ("install", "剪映安装目录", "directory", str(builder.JY_INSTALL_DIR)),
    ("target_version", "目标剪映版本", "choice", "auto", {"auto": "跟随安装版本", "9.0.1": "9.0.1"}),
    ("fps", "草稿帧率", "choice", "30", {"24": "24 fps", "25": "25 fps", "30": "30 fps", "50": "50 fps", "60": "60 fps"}),
    ("cut_outside", "仅保留画面选区", "bool", True),
    ("audio_mode", "音频来源", "choice", "auto",
     {"auto": "跟随阶段 3 或按源轨推断", "default": "视频默认音轨", "split": "手选游戏与麦克风轨", "mixed": "手选混合轨"}),
    ("game_volume", "游戏音量（%）", "number", 50),
    ("mic_volume", "麦克风音量（%）", "number", 130),
    ("cut_dialogue_audio", "按对白裁剪麦克风", "bool", True),
    ("audio_pre_ms", "对白前扩展（毫秒）", "number", 100),
    ("audio_post_ms", "对白后扩展（毫秒）", "number", 100),
    ("hide_low_volume", "过滤低音量对白", "bool", False),
    ("low_volume_threshold", "低音量阈值（dBFS）", "number", -45),
    ("classic_layout", "使用经典布局", "bool", True),
    ("classic_swap_avatars", "交换经典布局的头像位置", "bool", False),
    ("cover_default_font", "封面默认字体", "file", builder.DEFAULT_FONT_PATH),
    ("subtitle_style", "自定义字幕样式", "object", {}),
    ("layout_positions", "画布位置与比例", "object", {}),
    ("people", "人物与表情目录", "object", {}),
    ("person_styles", "人物字幕样式", "object", {}),
]
DEFAULT_PARAMETERS = {key for key, _, kind, *_ in FIELDS if kind in {"bool", "number", "choice"}}
PROJECT_LAYOUT_KEYS = ("classic_layout", "layout_positions", "people", "person_styles")


def read_object(path):
    try:
        data = read_json(path, encoding="utf-8-sig")
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError(f"配置应为 JSON 对象：{path}")
    return data


def default_settings(global_settings=None):
    global_settings = read_object(SETTINGS) if global_settings is None else global_settings
    values = {"use_defaults": True, **{key: value for key, _, _, value, *_ in FIELDS}}
    values.update({key: global_settings[key] for key in ("draft_root", "cover_default_font") if global_settings.get(key)})
    values.update(global_settings.get("export_defaults", {}))
    return values


def save_defaults(values):
    with resource_lock("draft-export-settings:" + os.path.normcase(str(SETTINGS))):
        settings = read_object(SETTINGS)
        settings["export_defaults"] = {**settings.get("export_defaults", {}), **values}
        write_json(SETTINGS, settings)


def save_project_layout(workspace, track, settings, visual):
    """Persist only the edited layout in the project settings format."""
    path = workspace.resolve() / "jianying_config.json"
    with resource_lock("draft-project-layout:" + os.path.normcase(str(path))):
        project = read_object(path)
        project["classic_layout"] = visual.get("classic_layout", settings["classic_layout"])
        if type(project["classic_layout"]) is not bool:
            raise ValueError("无效的草稿布局模式。")
        people = project.get("people", {})
        positions = project.get("layout_positions", {})
        styles = project.get("person_styles", {})
        for person in voice_people(track):
            options = visual.get("people", {}).get(person, {})
            layers = visual.get("layers", {}).get(person, {})
            changes = {key: options[key] for key in ("gif_slot", "custom_avatar_position", "flip_horizontal")
                       if key in options}
            if "avatar" in layers:
                key = f"gif_person_{person}"
                positions[key] = layers["avatar"]
                changes["gif_layout"] = key
            if "subtitle" in layers:
                key = f"text_person_{person}"
                positions[key] = layers["subtitle"]
                changes["text_slot"] = key.removeprefix("text_")
            if "style" in layers:
                styles[person] = {**(styles.get(person) or {}), **layers["style"]}
            if changes:
                people[person] = {**people.get(person, {}), **changes}
        project.update(people=people, layout_positions=positions, person_styles=styles)
        write_json(path, project)
    return {key: project[key] for key in PROJECT_LAYOUT_KEYS}


def save_project_cover(workspace, track_id, cover):
    """Persist the chosen draft cover per preview track in this workspace."""
    if not isinstance(track_id, str) or not track_id or not isinstance(cover, dict):
        raise ValueError("无效的预览轨道或封面设置。")
    path = workspace.resolve() / "jianying_config.json"
    with resource_lock("draft-project-cover:" + os.path.normcase(str(path))):
        project = read_object(path)
        covers = project.get("draft_cover_selections", {})
        if not isinstance(covers, dict):
            covers = {}
        covers[track_id] = cover
        project["draft_cover_selections"] = covers
        write_json(path, project)
    return {"saved": True}


def schema():
    fields = []
    for key, label, kind, _, *choices in FIELDS:
        fields.append({"key": key, "label": label, "kind": kind, "choices": choices[0] if choices else {}})
    return fields


def audio_streams(video):
    executable = shutil.which("ffprobe")
    if not executable:
        return []
    result = subprocess.run(
        [executable, "-v", "error", "-select_streams", "a", "-show_entries", "stream=index:stream_tags=title,language",
         "-of", "json", str(video)], capture_output=True, encoding="utf-8", errors="replace", timeout=30,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode:
        return []
    return [{"id": str(item["index"]), "name": f'第 {index} 条 · 源流 {item["index"]}'
             + (f" · {label}" if (label := item.get("tags", {}).get("title") or item.get("tags", {}).get("language")) else "")}
            for index, item in enumerate(json.loads(result.stdout).get("streams", []), 1)]


def selected_track(preview, track_id):
    track = next((track for track in preview.get("tracks", []) if track.get("id") == track_id), None)
    if track is None:
        raise ValueError("请选择一个有效的预览轨。")
    return track


def dialog_info(workspace, video):
    project = read_object(workspace / "jianying_config.json")
    global_settings = read_object(SETTINGS)
    defaults = default_settings(global_settings)
    settings = dict(defaults)
    settings.update({key: project[key] for key, *_ in FIELDS if key in project and key not in ("install", "draft_root")})
    if str(settings["target_version"]) == "6.0.1":
        settings["target_version"] = "auto"
    streams = audio_streams(video)
    profiles = [{"id": slot, "name": f'{int(slot):02d} · {profile["name"]}'}
                for slot, profile in sorted(load_profiles().items(), key=lambda entry: int(entry[0]))
                if profile["players"] or profile["expression_directory"]]
    return {"fields": schema(), "settings": settings, "streams": streams, "player_profiles": profiles,
            "defaults": {key: defaults[key] for key in DEFAULT_PARAMETERS}, "use_defaults": defaults["use_defaults"],
            "project_layout_mode": "classic_layout" in project,
            "draft_cover_selections": project.get("draft_cover_selections", {}),
            "title": str(project.get("project_name_base") or video.stem),
            "track_id": project.get("preview_track_id", ""), "cover_image": project.get("cover_image", ""),
            "cover_mode": project.get("cover_mode", ""), "has_custom_cover": isinstance(project.get("custom_cover"), dict)}


def preview_video_info(video):
    from fractions import Fraction

    metadata = {}
    ffprobe = shutil.which("ffprobe")
    if ffprobe:
        try:
            result = subprocess.run([ffprobe, "-v", "error", "-select_streams", "v:0",
                                     "-show_entries", "format=duration:stream=width,height,avg_frame_rate",
                                     "-of", "json", str(video)], capture_output=True, text=True, timeout=15,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if not result.returncode:
                metadata = json.loads(result.stdout)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
    stream = (metadata.get("streams") or [{}])[0]
    try:
        duration = float(metadata.get("format", {}).get("duration", 0))
    except (TypeError, ValueError):
        duration = 0
    try:
        fps = float(Fraction(stream.get("avg_frame_rate", "0/1")))
    except (TypeError, ValueError, ZeroDivisionError):
        fps = 0
    width, height = stream.get("width"), stream.get("height")
    if not width or not height:
        from pyJianYingDraft import VideoMaterial
        material = VideoMaterial(str(video))
        width, height = material.width, material.height
        duration = duration or material.duration / 1e6
    return {"width": width, "height": height, "duration": duration if math.isfinite(duration) and duration > 0 else 0,
            "frame_step": 1 / fps if 0 < fps <= 1000 else 0.04}


def cover_context(workspace, track, settings):
    from pipeline.cover_assets import new_cover, validate_cover

    covers = (track.get("cover") or {}).get("candidates", [])
    custom = read_object(workspace / "jianying_config.json").get("custom_cover")
    for cover in [*covers, *([custom] if isinstance(custom, dict) else [])]:
        validate_cover(cover)
    return {"first_seconds": source_cover_seconds(track, {"id": "first"}, settings),
            "custom": custom, "candidates": covers, "template": new_cover(),
            "fonts": [{"name": name, "path": path} for name, path in builder.list_fonts(
                Path(settings.get("install") or builder.JY_INSTALL_DIR))]}


def layered_cover_image(workspace, video, cover, font, canvas=None, *, capture_layer=None):
    from PIL import Image
    from pipeline.cover_assets import cover_jpeg, render_cover
    from pipeline.jianying_cover import extract_cover_frame

    design = cover["design"]
    frame = None
    if cover.get("background_frame"):
        frame = Image.open(BytesIO(extract_cover_frame(video, cover.get("seconds", 0))))
    try:
        if canvas is not None:
            return cover_jpeg(design, workspace, font, canvas, background_image=frame)
        width, height = design.get("canvas_size", [1920, 1080])
        scale = min(1, 850 / max(width, height))
        size = max(1, round(width * scale)), max(1, round(height * scale))
        image, bounds = render_cover(design, workspace, font, size=size, return_bounds=True, background_image=frame,
                                     capture_layer=capture_layer)
        return image, {key: [box[0] / size[0], box[1] / size[1], box[2] / size[0], box[3] / size[1]]
                       for key, box in bounds.items()}
    finally:
        if frame is not None:
            frame.close()


def cover_bytes(workspace, video, track, cover, settings, canvas):
    from pipeline.cover_assets import cover_jpeg
    from pipeline.jianying_cover import extract_cover_frame, prepare_cover

    settings_font = cover.get("font") or settings["cover_default_font"]
    cover_id = cover.get("id", "first")
    if cover_id == "edited":
        return layered_cover_image(workspace, video, cover, settings_font, canvas)
    if cover_id == "file":
        if not cover.get("path"):
            raise ValueError("请选择封面图片。")
        return prepare_cover(cover["path"], canvas)
    if cover_id == "custom":
        selected = read_object(workspace / "jianying_config.json").get("custom_cover")
        if not selected:
            raise ValueError("未找到项目原有的分层封面。")
        return cover_jpeg(selected, workspace, settings_font, canvas)
    if cover_id.startswith("candidate:"):
        key = cover_id.removeprefix("candidate:")
        selected = next((item for item in (track.get("cover") or {}).get("candidates", []) if item["id"] == key), None)
        if selected is None:
            raise ValueError("所选封面已不存在。")
        return cover_jpeg(selected, workspace, settings_font, canvas)
    seconds = source_cover_seconds(track, cover, settings)
    return prepare_cover(BytesIO(extract_cover_frame(video, seconds)), canvas)


def source_cover_seconds(track, cover, settings):
    if cover.get("id") == "frame":
        return cover.get("seconds", 0)
    else:
        scenes = [clip for clip in track["clips"] if clip.get("track") == "scenes"]
        first = min(scenes, key=lambda clip: clip["start"], default={})
        order = track.get("play_order") or []
        if order and settings.get("cut_outside", True):
            by_source = {clip.get("src"): clip for clip in scenes}
            first = next((by_source[key] for key in order if key in by_source), first)
        if not settings.get("cut_outside", True):
            first = {}
        return first.get("start", 0)


def numeric(settings, key, minimum, maximum):
    value = float(settings[key])
    if not math.isfinite(value) or not minimum <= value <= maximum:
        label = next(row[1] for row in FIELDS if row[0] == key)
        raise ValueError(f"{label}须在 {minimum} 至 {maximum} 之间。")
    return value


def resolve_audio(workspace, video, streams, settings, selected):
    from pipeline.audio_cache import ensure_source_audios, read_phase3_audio_labels

    mode = settings["audio_mode"]
    available = [int(stream["id"]) for stream in streams]
    tmp = workspace / "tmp"
    roles = {role: int(index) for index, role in read_phase3_audio_labels(video, tmp).items() if int(index) in available}
    pair = [roles["游戏音"], roles["麦克风"]] if "游戏音" in roles and "麦克风" in roles else None
    outputs = []
    if mode == "auto":
        if pair:
            # When stage 3 published both split roles and a mixed fallback,
            # prefer the split pair so low-volume filtering can use the mic track.
            outputs = list(zip(("游戏轨", "麦克风轨"), ("game", "player"), pair))
        elif "混合音轨" in roles:
            outputs = [("混合音轨", "mixed", roles["混合音轨"])]
        else:
            raise ValueError("音频来源设为跟随阶段 3，但阶段 3 没有提供可用的游戏/麦克风分轨或混合轨记录。")
    elif mode == "split":
        raw = (selected.get("game"), selected.get("mic"))
        if not all(value in {str(i) for i in available} for value in raw) or raw[0] == raw[1]:
            raise ValueError("请选择两条不同的源音轨作为游戏轨和麦克风轨。")
        outputs = [("游戏轨", "game", int(raw[0])), ("麦克风轨", "player", int(raw[1]))]
    elif mode == "mixed":
        if selected.get("mixed") not in {str(i) for i in available}:
            raise ValueError("请选择要使用的混合源音轨。")
        outputs = [("混合音轨", "mixed", int(selected["mixed"]))]
    elif mode == "default":
        return []
    else:
        raise ValueError(f"未知音频来源模式：{mode}")
    if not outputs:
        raise ValueError("音频来源参数没有解析出任何音轨，请检查前端传入的音频来源和源轨选择。")
    paths = ensure_source_audios(str(video), tmp, [item[2] for item in outputs])
    volumes = {"game": numeric(settings, "game_volume", 0, 200) / 100,
               "player": numeric(settings, "mic_volume", 0, 200) / 100} if len(outputs) == 2 else {"mixed": 1.0}
    return [{"name": name, "role": role, "path": str(path), "volume": volumes[role]}
            for (name, role, _), path in zip(outputs, paths, strict=True)]


def person_folders(person, name, base, edits, profile, legacy):
    regular, companion = profile_directories(profile if person.startswith(("player:", "unassigned:player")) else None, name)
    return {
        "expression_directory": edits.get("expression_directory", regular or base.get("expression_directory") or
                                          base.get("gif_directory") or expression_directory(legacy, name)),
        "companion_expression_directory": edits.get("companion_expression_directory",
                                                     companion or base.get("companion_expression_directory") or ""),
    }


def voice_people(track):
    voices = {}
    for clip in track["clips"]:
        if clip.get("track") == "voice":
            person = builder.speaker_key(clip)
            if person not in voices or (not voices[person].get("player_name") and clip.get("player_name")):
                voices[person] = clip
    return voices


def layout_settings(track, settings, visual=None, profile=None):
    from pipeline.emotion_mapping import resolve_expression_directory

    voices = voice_people(track)
    visual = visual or {}
    configured = settings.get("people", {})
    overrides = visual.get("people", {})
    players = selected_profile()
    enabled, folders, sides, layouts = set(), {}, {}, {}
    layout = {**builder.DEFAULT_LAYOUT_POSITIONS, **settings.get("layout_positions", {})}
    for index, (person, clip) in enumerate(sorted(voices.items())):
        item = {**configured.get(person, {}), **overrides.get(person, {})}
        item.setdefault("flip_horizontal", bool(item.get("flip_vertical")))
        if not item.get("enabled", person.startswith("player:") or person == "unassigned:player"):
            continue
        enabled.add(person)
        directories = person_folders(person, clip.get("player_name") or "", configured.get(person, {}),
                                     overrides.get(person, {}), profile, players)
        folder = directories["companion_expression_directory" if item.get("companion") else "expression_directory"]
        if folder:
            folders[person] = str(resolve_expression_directory(folder))
        sides[person] = item.get("positions", ["left", "right"])
        item.setdefault("gif_slot", "left" if index % 2 == 0 else "right")
        item["subtitle_style"] = settings.get("person_styles", {}).get(person)
        layouts[person] = item
    if not enabled and not any("enabled" in item for item in overrides.values()):
        enabled = set(voices)
    style = settings.get("subtitle_style")
    classic = visual.get("classic_layout", settings["classic_layout"])
    if classic:
        layouts = builder.classic_speaker_layouts(layouts, enabled, swap=settings["classic_swap_avatars"])
        for person, item in layouts.items():
            if "gif_slot" in overrides.get(person, {}):
                item["gif_slot"] = overrides[person]["gif_slot"]
        layout = builder.classic_layout_positions(layout, layouts)
        style = builder.CLASSIC_SUBTITLE_STYLE
        for item in layouts.values():
            item["subtitle_style"] = style
    for person in enabled:
        edits = visual.get("layers", {}).get(person, {})
        if not edits:
            continue
        item = layouts.setdefault(person, {})
        if "subtitle" in edits and not classic:
            item["text_slot"] = f"text_native_{person}"
            layout[item["text_slot"]] = edits["subtitle"]
        if "avatar" in edits and (not classic or item.get("custom_avatar_position")):
            item["gif_layout"] = f"gif_native_{person}"
            layout[item["gif_layout"]] = edits["avatar"]
        if "style" in edits and not classic:
            item["subtitle_style"] = {**builder.merge_subtitle_style(item.get("subtitle_style") or style), **edits["style"]}
    return {"layout_positions": layout, "subtitle_style": style, "selected_people": enabled, "classic_layout": classic,
            "emotion_dirs": folders, "speaker_positions": sides, "speaker_layouts": layouts}


def player_export_options(track, settings, visual, profile):
    layout = layout_settings(track, settings, visual, profile)
    configured = settings.get("people", {})
    overrides = (visual or {}).get("people", {})
    legacy = selected_profile()
    people = []
    for person, clip in sorted(voice_people(track).items()):
        if not person.startswith("player:") and person != "unassigned:player":
            continue
        name = clip.get("player_name") or ""
        base, edits = configured.get(person, {}), overrides.get(person, {})
        values = {**base, **edits}
        people.append({
            "id": person,
            "name": name or ("未分配玩家" if person == "unassigned:player" else person.removeprefix("player:")),
            "enabled": person in layout["selected_people"],
            "companion": bool(values.get("companion")),
            "flip_horizontal": bool(values.get("flip_horizontal", values.get("flip_vertical"))),
            **person_folders(person, name, base, edits, profile, legacy),
        })
    return people


def layout_editor_data(track, request):
    from pipeline.emotion_mapping import emotion_preview_image_names
    settings, visual = request["settings"], request.get("visual_layout") or {}
    profile = export_profile(request.get("player_profile_id"))
    classic = visual.get("classic_layout", settings["classic_layout"])
    layout = layout_settings(track, settings, {**visual, "classic_layout": classic}, profile)
    alternate = layout_settings(track, settings, {**visual, "classic_layout": not classic}, profile)
    global_players = selected_profile()
    speakers = {}
    for clip in track["clips"]:
        if clip.get("track") == "voice":
            speakers.setdefault(builder.speaker_key(clip), []).append(clip)
    def effective(data, person, side):
        positions = data["layout_positions"]
        item = data["speaker_layouts"].get(person, {})
        side = item.get("gif_slot", side)
        text_key = item.get("text_slot") or "center"
        if not text_key.startswith("text_"):
            text_key = "text_" + text_key
        return {"subtitle": positions.get(text_key, positions["text_center"]),
                "avatar": positions.get(item.get("gif_layout") or f"gif_{side}", positions["gif_left"]),
                "style": builder.merge_subtitle_style(item.get("subtitle_style") or data["subtitle_style"])}

    people = []
    classic_presets = builder.classic_layout_positions({}, {})
    for index, (person, clips) in enumerate(sorted(speakers.items())):
        saved = {**settings.get("people", {}).get(person, {}), **visual.get("people", {}).get(person, {})}
        item = layout["speaker_layouts"].get(person, saved)
        side = item.get("gif_slot", "left" if index % 2 == 0 else "right")
        name = next((c.get("player_name") for c in clips if c.get("player_name")), "")
        text = max((str(c["label"]) for c in clips if c.get("label")), key=len, default="字幕示例")
        people.append({
            "id": person, "name": name or ("NPC" if person == "unassigned:npc" else
                                           "未分配玩家" if person == "unassigned:player" else person),
            "text": text, "samples": list(dict.fromkeys(str(c["label"]) for c in clips if c.get("label"))),
            "enabled": person in layout["selected_people"],
            "companion": bool(saved.get("companion")),
            "custom_avatar_position": bool(saved.get("custom_avatar_position")),
            "flip_horizontal": bool(saved.get("flip_horizontal", saved.get("flip_vertical", False))),
            "side": side,
            **person_folders(person, name, settings.get("people", {}).get(person, {}),
                             visual.get("people", {}).get(person, {}), profile, global_players),
            "classic": effective(layout if classic else alternate, person, side),
            "custom": effective(alternate if classic else layout, person, side),
            "custom_avatar": settings.get("layout_positions", {}).get(saved.get("gif_layout") or f"gif_person_{person}"),
        })
    if not people:
        people.append({"id": "", "name": "字幕示例", "text": "当前预览轨暂无对白", "enabled": True,
                       "classic": effective(layout if classic else alternate, "", "left"),
                       "custom": effective(alternate if classic else layout, "", "left")})
    fonts = [{"id": path, "name": name} for name, path in builder.list_fonts(Path(settings["install"]))]
    effects = [{"id": "", "name": "无花字", "path": ""},
               {"id": builder.DEFAULT_EFFECT_STYLE_ID, "name": "默认花字", "path": builder.DEFAULT_EFFECT_STYLE_PATH}]
    effects.extend({"id": item["id"], "name": item["label"], "path": item["path"]}
                   for item in builder.list_effect_details() if item["id"] != builder.DEFAULT_EFFECT_STYLE_ID)
    return {"people": people, "classic": classic,
            "classic_swap_avatars": bool(settings["classic_swap_avatars"]), "classic_positions": classic_presets,
            "png": emotion_preview_image_names(), "companion_png": emotion_preview_image_names(companion=True),
            "fonts": fonts, "effects": effects}


def existing_draft(target, overwrite):
    try:
        current = target.lstat()
    except FileNotFoundError:
        return None
    if (not stat.S_ISDIR(current.st_mode)
            or getattr(current, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise FileExistsError(f"草稿路径已被文件或链接占用，请改用其他名称：{target}")
    if not overwrite:
        raise FileExistsError(f"同名草稿已存在，请勾选覆盖或改用其他名称：{target}")
    if not any((target / name).is_file() for name in ("draft_content.json", "draft_meta_info.json")) and any(target.iterdir()):
        raise FileExistsError(f"同名目录里有其他文件，请改用其他草稿名称：{target}")
    return current.st_dev, current.st_ino, current.st_mtime_ns


def replace_draft(stage, target, registration, payload, *, replacing, retain_previous=False):
    backup = Path(tempfile.mkdtemp(prefix=".draft-backup-", dir=target.parent)) if replacing else None
    old = backup / target.name if backup else None
    published = False
    try:
        if old is not None:
            target.rename(old)
        stage.rename(target)
        published = True
        registration.write_root_meta_info(payload)
    except Exception:
        try:
            if published:
                target.rename(stage)
            if old is not None and old.exists():
                old.rename(target)
        except OSError as recovery_error:
            if backup is not None:
                raise RuntimeError(f"草稿替换失败，原草稿保留在：{old}") from recovery_error
            raise
        if backup is not None:
            backup.rmdir()
        raise
    if backup is not None and not retain_previous:
        shutil.rmtree(backup, ignore_errors=True)
    return old if retain_previous else None


def publish_draft(target, install, draft, image, *, expected_existing=None, retain_previous=False):
    from pyJianYingDraft import DraftCryptoConfig, JianyingDraftCryptoCodec
    from pyJianYingDraft.draft_codec import load_json_object_with_codec
    from pyJianYingDraft.draft_folder import assets
    from pyJianYingDraft.draft_registration import DraftFolderRegistration
    from pipeline.jianying_cover import apply_cover_metadata

    codec = JianyingDraftCryptoCodec(DraftCryptoConfig(jy_install_dir=install))
    root = target.parent
    user_data = root.parent.parent if root.name == "com.lveditor.draft" and root.parent.name == "Projects" else None
    registration = DraftFolderRegistration(str(root), user_data_path=str(user_data) if user_data else None,
                                           content_codec=codec)
    draft["name"] = target.name
    lock = os.path.normcase(str(Path(registration.root_meta_info_path()).resolve()))
    with tempfile.TemporaryDirectory(prefix=".export-", dir=root) as temporary:
        stage = Path(temporary) / "draft"
        stage.mkdir()
        meta = read_json(assets.get_asset_path("DRAFT_META_TEMPLATE"))
        if image is not None:
            apply_cover_metadata(draft, meta, stage, image, published_folder=target)
            (stage / "draft_cover.jpg").write_bytes(image)
        main = stage / "draft_content.json"
        main.write_bytes(codec.encode(json.dumps(draft, ensure_ascii=False)))
        verified, _ = load_json_object_with_codec(main, content_codec=codec)
        if verified != draft:
            raise RuntimeError("草稿写入校验失败。")
        with resource_lock("jianying-registration:" + lock):
            ensure_jianying_closed()
            if existing_draft(target, expected_existing is not None) != expected_existing:
                raise FileExistsError(f"草稿目录已变化，请重新确认后导出：{target}")
            now = registration.current_timestamp_us()
            meta.update(draft_id=draft["id"], draft_name=target.name, draft_fold_path=target.as_posix(),
                        draft_root_path=str(root), tm_duration=draft["duration"],
                        tm_draft_create=now, tm_draft_modified=now, draft_new_version=draft.get("new_version", ""))
            builder.sync_media_metadata(draft, meta)
            write_json(stage / "draft_meta_info.json", meta)
            payload = registration.read_root_meta_payload()
            payload["all_draft_store"] = [entry for entry in payload["all_draft_store"] if not same_draft_folder(entry, target)]
            entry = registration.build_root_meta_entry(
                existing_entry=None, draft_json_file=str(target / main.name), draft_name=target.name,
                draft_path=str(target), draft_id=draft["id"], draft_new_version=draft.get("new_version", ""),
                tm_draft_create=now, tm_draft_modified=now, tm_duration=draft["duration"],
                timeline_materials_size=meta.get("draft_timeline_materials_size_", 0))
            registration.upsert_root_meta_entry(payload["all_draft_store"], entry, str(target), draft["id"])
            return replace_draft(stage, target, registration, payload, replacing=expected_existing is not None,
                                 retain_previous=retain_previous)


def export_draft(workspace, video, preview, track, request, progress=None):
    notify = progress if progress is not None else lambda _stage: None
    notify("检查草稿设置")
    ensure_jianying_closed()
    settings = request["settings"]
    name = request["name"].strip()
    if (not name or name.endswith(".") or PureWindowsPath(name).is_reserved()
            or re.search(r'[<>:"/\\|?*\x00-\x1f]', name)):
        raise ValueError("请输入有效的草稿名称。")
    root = Path(settings["draft_root"]).expanduser().resolve()
    if not settings["draft_root"].strip() or not root.is_dir():
        raise FileNotFoundError(f"剪映草稿目录不存在：{root}")
    target = root / name
    expected_existing = existing_draft(target, request.get("overwrite") is True)
    install = Path(settings["install"]).expanduser().resolve()
    if not settings["install"].strip() or not install.is_dir():
        raise FileNotFoundError(f"剪映安装目录不存在：{install}")
    version = ({"app_version": "9.0.1", "new_version": "143.0.0", "version": 360000}
               if settings["target_version"] == "9.0.1" else builder.detect_local_draft_version(root, install))
    layout = layout_settings(track, settings, request.get("visual_layout"), export_profile(request.get("player_profile_id")))
    template = builder.create_blank_template(video, layout["layout_positions"], layout["subtitle_style"],
                                             fps=int(settings["fps"]), version_reference=version)
    notify("准备音轨与缓存")
    audio = resolve_audio(workspace, video, audio_streams(video), settings, request.get("audio", {}))
    cut_dialogue = bool(settings["cut_dialogue_audio"] and any(item["role"] == "player" for item in audio))
    notify("组装画面、字幕和音频")
    draft, report = builder.build_content(
        template, preview, track["id"], cut_outside=settings["cut_outside"], audio_tracks=audio,
        audio_cache_dir=workspace / "tmp", cut_dialogue_audio=cut_dialogue,
        audio_pre_ms=numeric(settings, "audio_pre_ms", 0, 10000) if cut_dialogue else 0,
        audio_post_ms=numeric(settings, "audio_post_ms", 0, 10000) if cut_dialogue else 0,
        low_volume_threshold=numeric(settings, "low_volume_threshold", -120, 0) if settings["hide_low_volume"] else None,
        version_reference=version, allow_empty_voice=True, **layout)
    notify("生成封面")
    image = cover_bytes(workspace, video, track, request["cover"], settings, draft["canvas_config"])
    notify("写入并登记草稿")
    publish_draft(target, install, draft, image, expected_existing=expected_existing)
    return {"output": str(target), "overwritten": expected_existing is not None,
            "duration": draft["duration"], "dialogues": report["dialogue_count"],
            "picture_segments": report["main_segment_count"],
            "latest_source_end_us": report["latest_source_end_us"],
            "skipped": len(report.get("skipped_timing_dialogues", []))}


def handle(request, progress=None):
    workspace, video = Path(request["workspace"]), Path(request["video"]).resolve()
    if not video.is_file():
        raise FileNotFoundError(f"找不到主视频：{video}")
    if request["action"] == "info":
        return dialog_info(workspace, video)
    if request["action"] == "save-cover-selection":
        return save_project_cover(workspace, request.get("track_id", ""), request.get("cover"))
    if request["action"] == "preview-video-info":
        return preview_video_info(video)
    if request["action"] == "layout-frame":
        from pipeline.jianying_cover import extract_cover_frame
        try:
            frame = extract_cover_frame(video, request["seconds"], preview=True)
        except (OSError, RuntimeError, ValueError):
            frame = b""
        return {"frame": base64.b64encode(frame).decode("ascii")}
    preview = request["preview"]
    track = selected_track(preview, request["track_id"])
    if request["action"] == "cover-context":
        return cover_context(workspace, track, request["settings"])
    if request["action"] == "cover-font":
        font = request["font"]
        if not Path(font).is_file():
            raise ValueError("请选择有效的封面字体。")
        save_defaults({"cover_default_font": font})
        return {}
    if request["action"] == "cover-export":
        from pyJianYingDraft import VideoMaterial
        material = VideoMaterial(str(video))
        canvas = {"width": material.width, "height": material.height}
        raw = cover_bytes(workspace, video, track, request["cover"], request["settings"], canvas)
        return {"image": base64.b64encode(raw).decode("ascii")}
    if request["action"] == "cover":
        from PIL import Image
        cover = request["cover"]
        settings = request["settings"]
        bounds = {}
        layers = {}
        thumbnail = BytesIO()
        if cover.get("id") == "edited":
            def capture_layer(key, layer):
                bitmap = BytesIO()
                if max(layer.size) > 850:
                    ratio = 850 / max(layer.size)
                    layer = layer.resize(tuple(max(1, round(length * ratio)) for length in layer.size),
                                         Image.Resampling.LANCZOS)
                layer.save(bitmap, format="PNG", compress_level=1)
                layers[key] = base64.b64encode(bitmap.getvalue()).decode("ascii")

            image, bounds = layered_cover_image(
                workspace, video, cover, cover.get("font") or settings["cover_default_font"],
                capture_layer=capture_layer if cover.get("interactive_preview") else None)
            image.convert("RGB").save(thumbnail, format="JPEG", quality=88)
        else:
            raw = cover_bytes(workspace, video, track, cover, settings, {"width": 640, "height": 360})
            with Image.open(BytesIO(raw)) as image:
                image.thumbnail((640, 640))
                image.save(thumbnail, format="JPEG", quality=85)
        return {"image": base64.b64encode(thumbnail.getvalue()).decode("ascii"), "bounds": bounds, "layers": layers,
                "seconds": source_cover_seconds(track, cover, settings)}
    source = request.get("speech") or {}
    if source:
        builder.enrich_preview_for_draft(preview, source)
    if request["action"] == "player-options":
        profile = export_profile(request.get("player_profile_id"))
        return {"people": player_export_options(track, request["settings"], request.get("visual_layout"), profile)}
    if request["action"] == "layout":
        return layout_editor_data(track, request)
    if request["action"] == "save-project-layout":
        return {"layout": save_project_layout(workspace, track, request["settings"], request["visual_layout"])}
    return export_draft(workspace, video, preview, track, request, progress)


def main():
    try:
        request = json.load(sys.stdin)
        with redirect_stdout(sys.stderr):
            progress = None
            if request.get("action") == "export" and request.get("progress") is True:
                def progress(stage):
                    print("[draft-progress] " + stage, file=sys.stderr, flush=True)
            response = handle(request, progress)
    except Exception as error:
        response = {"error": generation_error_guidance(error)}
    print(json.dumps(response, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()
