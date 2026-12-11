"""Read a local Jianying draft and export JSON, timeline CSV and a summary.

Run with the project's Python environment; encrypted drafts require the local
Jianying installation containing videoeditor.dll. Never saves the source draft.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
from collections import Counter
from importlib.metadata import distribution
from pathlib import Path

from pyJianYingDraft import DraftCryptoConfig, JianyingDraftCryptoCodec
from pyJianYingDraft.draft_codec import load_json_object_with_codec


def dump_json(path: Path, data: object) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def text_content(material: dict) -> str:
    content = material.get("content", "")
    if isinstance(content, str):
        try:
            content = json.loads(content)
        except json.JSONDecodeError:
            return content
    return content.get("text", "") if isinstance(content, dict) else ""


def time_range(value: dict | None) -> dict | None:
    if value is None:
        return None
    start, duration = value.get("start", 0), value.get("duration", 0)
    return {"start_us": start, "duration_us": duration,
            "start_seconds": start / 1e6, "duration_seconds": duration / 1e6,
            "end_seconds": (start + duration) / 1e6}


def inspect(source: Path, output: Path, install_dir: Path | None) -> dict:
    source, output = source.resolve(), output.resolve()
    if not source.is_dir():
        raise NotADirectoryError(source)
    if output == source or source in output.parents:
        raise ValueError("Output must be outside the source draft directory")
    main = next((source / name for name in ("draft_info.json", "draft_content.json")
                 if (source / name).is_file()), None)
    if main is None:
        raise FileNotFoundError("No draft_info.json or draft_content.json found")
    output.mkdir(parents=True, exist_ok=True)
    codec = JianyingDraftCryptoCodec(DraftCryptoConfig(jy_install_dir=install_dir))
    files, decoded = [], {}
    for path in sorted(source.glob("*.json")):
        raw = path.read_bytes()
        entry = {"file": path.name, "size_bytes": len(raw),
                 "sha256_before": hashlib.sha256(raw).hexdigest()}
        files.append(entry)
        if not raw:
            entry["status"] = "empty"
            continue
        try:
            data, encrypted = load_json_object_with_codec(path, content_codec=codec)
        except Exception as exc:
            entry.update(status="error", error=str(exc))
            if path == main:
                raise
            continue
        entry.update(status="decoded", encrypted=encrypted)
        decoded[path.name] = data
        dump_json(output / path.name, data)

    draft = decoded[main.name]
    materials = draft.get("materials", {})
    lookup = {m["id"]: (kind, m) for kind, items in materials.items()
              if isinstance(items, list) for m in items if isinstance(m, dict) and m.get("id")}
    tracks, rows = [], []
    for index, track in enumerate(draft.get("tracks", [])):
        segments = []
        for seg_index, seg in enumerate(track.get("segments", [])):
            kind, material = lookup.get(seg.get("material_id"), (None, {}))
            target = time_range(seg.get("target_timerange"))
            origin = time_range(seg.get("source_timerange"))
            text = text_content(material) if kind == "texts" else ""
            name = material.get("material_name") or material.get("name") or ""
            path = material.get("path") or material.get("media_path") or ""
            segments.append({"index": seg_index, "id": seg.get("id"),
                             "material_id": seg.get("material_id"), "material_kind": kind,
                             "material_name": name, "path": path, "text": text,
                             "target": target, "source": origin,
                             "speed": seg.get("speed"), "volume": seg.get("volume"),
                             "visible": seg.get("visible"), "clip": seg.get("clip"),
                             "extra_material_refs": seg.get("extra_material_refs", [])})
            rows.append({"track_index": index, "track_type": track.get("type"),
                         "segment_index": seg_index, "segment_id": seg.get("id"),
                         "material_id": seg.get("material_id"), "material_name": name,
                         "path": path, "text": text,
                         "target_start_seconds": target["start_seconds"] if target else None,
                         "target_duration_seconds": target["duration_seconds"] if target else None,
                         "source_start_seconds": origin["start_seconds"] if origin else None,
                         "source_duration_seconds": origin["duration_seconds"] if origin else None,
                         "speed": seg.get("speed"), "volume": seg.get("volume")})
        tracks.append({"index": index, "id": track.get("id"), "name": track.get("name"),
                       "type": track.get("type"), "flag": track.get("flag"), "segments": segments})

    media = [{"kind": kind, "id": m.get("id"), "name": m.get("material_name", ""),
              "path": m.get("path", ""), "duration_seconds": m.get("duration", 0) / 1e6,
              "width": m.get("width"), "height": m.get("height"), "has_audio": m.get("has_audio")}
             for kind in ("videos", "audios") for m in materials.get(kind, [])]
    for entry in files:
        entry["sha256_after"] = hashlib.sha256((source / entry["file"]).read_bytes()).hexdigest()
        entry["source_unchanged"] = entry["sha256_before"] == entry["sha256_after"]
    package = distribution("pyjianyingdraft")
    summary = {"source_directory": str(source), "main_file": main.name,
               "library_version": package.version,
               "library_origin": json.loads(package.read_text("direct_url.json") or "null"),
               "jy_install_dir": str(install_dir) if install_dir else None,
               "name": draft.get("name") or source.name, "id": draft.get("id"),
               "duration_seconds": draft.get("duration", 0) / 1e6,
               "fps": draft.get("fps"), "canvas": draft.get("canvas_config"),
               "track_count": len(tracks), "segment_count": len(rows),
               "track_types": dict(Counter(t["type"] for t in tracks)),
               "material_counts": {k: len(v) for k, v in materials.items() if isinstance(v, list) and v},
               "media": media, "tracks": tracks, "source_files": files}
    dump_json(output / "summary.json", summary)
    dump_json(output / "materials.json", materials)
    with (output / "timeline.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        fields = list(rows[0]) if rows else ["track_index", "track_type", "segment_index"]
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    report = [f"# 剪映草稿：{summary['name']}", "",
              f"- 时长：{summary['duration_seconds']:.3f} 秒",
              f"- 帧率：{summary['fps']} fps",
              f"- 画布：{summary['canvas']}",
              f"- 轨道：{len(tracks)}；片段：{len(rows)}", "",
              "## 时间轴", "",
              "| 轨道 | 类型 | 素材 / 文本 | 时间轴起点（秒） | 时长（秒） |",
              "| --- | --- | --- | --- | --- |"]
    for row in rows:
        label = (row["text"] or row["material_name"]).replace("|", "\\|").replace("\n", " ")
        report.append(f"| {row['track_index']} | {row['track_type']} | {label} | "
                      f"{row['target_start_seconds']} | {row['target_duration_seconds']} |")
    report += ["", "## 素材路径", ""] + [f"- {m['name']}：`{m['path']}`" for m in media]
    report += ["", "原始时间单位为微秒，summary.json 和 timeline.csv 同时提供秒数。",
               "完整属性、特效、关键帧和素材引用保留在解密后的主 JSON 中。",
               "source_files 记录源 JSON 读取前后的 SHA-256，可检查解析期间是否发生变更。"]
    (output / "README.md").write_text("\n".join(report) + "\n", encoding="utf-8")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("draft_directory", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--jy-install-dir", type=Path)
    args = parser.parse_args()
    result = inspect(args.draft_directory, args.output, args.jy_install_dir)
    print(json.dumps({k: result[k] for k in
                      ("name", "duration_seconds", "fps", "track_count", "segment_count", "track_types")},
                     ensure_ascii=False, indent=2))
    print(f"Output: {args.output.resolve()}")


if __name__ == "__main__":
    main()
