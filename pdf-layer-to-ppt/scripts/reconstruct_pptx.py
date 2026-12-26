"""Validate a deck_scene.json, prepare verified PPTX assets, build .pptx, and read back to verify."""

import argparse
import hashlib
import json
import math
from pathlib import Path

from PIL import Image, ImageChops
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE, MSO_SHAPE_TYPE
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
from pptx.oxml import parse_xml
from pptx.oxml.ns import nsdecls, qn
from pptx.util import Emu, Pt

SHAPE_MAP = {
    "rect": MSO_SHAPE.RECTANGLE,
    "round_rect": MSO_SHAPE.ROUNDED_RECTANGLE,
    "oval": MSO_SHAPE.OVAL,
    "right_arrow": MSO_SHAPE.RIGHT_ARROW,
    "left_arrow": MSO_SHAPE.LEFT_ARROW,
    "up_arrow": MSO_SHAPE.UP_ARROW,
    "down_arrow": MSO_SHAPE.DOWN_ARROW,
}

ALIGN_MAP = {
    "left": PP_ALIGN.LEFT,
    "center": PP_ALIGN.CENTER,
    "right": PP_ALIGN.RIGHT,
    "justify": PP_ALIGN.JUSTIFY,
}

VALIGN_MAP = {
    "top": MSO_ANCHOR.TOP,
    "middle": MSO_ANCHOR.MIDDLE,
    "bottom": MSO_ANCHOR.BOTTOM,
}


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def is_hex6(val: object) -> bool:
    return isinstance(val, str) and len(val) == 6 and all(c in "0123456789abcdefABCDEF" for c in val)


def is_num(val: object) -> bool:
    return type(val) in (int, float) and math.isfinite(float(val))


def binary(mask: Image.Image) -> Image.Image:
    return mask.point(lambda v: 255 if v else 0)


def intersection(left: Image.Image, right: Image.Image) -> Image.Image:
    return ImageChops.darker(left, right)


def count_nonzero_mask(mask: Image.Image) -> int:
    return int(binary(mask).histogram()[255])


def aligned_asset(path: Path, size: tuple[int, int], mode: str) -> Image.Image:
    with Image.open(path) as im:
        require(im.size == size and im.mode == mode, f"Expected {size} {mode}: {path} (got {im.size} {im.mode})")
        return im.copy()


def normalize_paragraphs(entry: dict) -> list[dict]:
    if "paragraphs" in entry:
        paras = entry["paragraphs"]
        require(isinstance(paras, list) and len(paras) > 0, f"Empty paragraphs in {entry['id']}")
        norm: list[dict] = []
        for p in paras:
            runs = p.get("runs", [])
            require(isinstance(runs, list) and len(runs) > 0, f"Empty runs in {entry['id']}")
            norm_runs = []
            for r in runs:
                require(isinstance(r.get("text"), str), f"Missing run text in {entry['id']}")
                size_pt = float(r.get("sizePt", entry.get("sizePt", 14)))
                require(size_pt > 0, f"Invalid sizePt in {entry['id']}")
                color = r.get("color", entry.get("color", "000000"))
                require(is_hex6(color), f"Invalid run color in {entry['id']}: {color}")
                norm_runs.append({
                    "text": r["text"],
                    "font": r.get("font", entry.get("font", "")),
                    "sizePt": size_pt,
                    "color": color.upper(),
                    "bold": bool(r.get("bold", False)),
                    "italic": bool(r.get("italic", False)),
                    "underline": bool(r.get("underline", False)),
                })
            align = p.get("align", entry.get("align", "left"))
            require(align in ALIGN_MAP, f"Invalid align {align} in {entry['id']}")
            norm.append({
                "align": align,
                "lineSpacing": p.get("lineSpacing"),
                "spaceBeforePt": p.get("spaceBeforePt"),
                "spaceAfterPt": p.get("spaceAfterPt"),
                "bullet": bool(p.get("bullet", False)),
                "runs": norm_runs,
            })
        return norm

    # Shorthand single-string text_block
    require(isinstance(entry.get("text"), str) and entry["text"] != "", f"Missing text or paragraphs in {entry['id']}")
    size_pt = float(entry.get("sizePt", 14))
    require(size_pt > 0, f"Invalid sizePt in {entry['id']}")
    color = entry.get("color", "000000")
    require(is_hex6(color), f"Invalid color in {entry['id']}: {color}")
    align = entry.get("align", "left")
    require(align in ALIGN_MAP, f"Invalid align in {entry['id']}")
    lines = entry["text"].replace("\r\n", "\n").split("\n")
    return [
        {
            "align": align,
            "lineSpacing": entry.get("lineSpacing"),
            "spaceBeforePt": None,
            "spaceAfterPt": None,
            "bullet": False,
            "runs": [
                {
                    "text": ln,
                    "font": entry.get("font", ""),
                    "sizePt": size_pt,
                    "color": color.upper(),
                    "bold": bool(entry.get("bold", False)),
                    "italic": bool(entry.get("italic", False)),
                    "underline": bool(entry.get("underline", False)),
                }
            ],
        }
        for ln in lines
    ]


def validate_box(box: object, size: tuple[int, int], label: str, allow_line: bool = False) -> list[int]:
    require(isinstance(box, list) and len(box) == 4 and all(is_num(v) for v in box), f"Invalid boxPx: {label}")
    x1, y1, x2, y2 = [int(round(float(v))) for v in box]
    if not allow_line:
        require(x1 < x2 and y1 < y2, f"Non-positive boxPx area: {label}")
    require(0 <= min(x1, x2) and max(x1, x2) <= size[0] and 0 <= min(y1, y2) and max(y1, y2) <= size[1],
            f"boxPx outside canvas {size}: {label} ({box})")
    return [x1, y1, x2, y2]


def px_box_to_emu(box_px: list[int], img_size: tuple[int, int], slide_pt: tuple[float, float]) -> dict:
    sx = slide_pt[0] / img_size[0]
    sy = slide_pt[1] / img_size[1]
    x1, y1, x2, y2 = box_px
    return {
        "leftEmu": int(round(Pt(x1 * sx))),
        "topEmu": int(round(Pt(y1 * sy))),
        "widthEmu": int(round(Pt((x2 - x1) * sx))),
        "heightEmu": int(round(Pt((y2 - y1) * sy))),
    }


def prepare_slide(slide_spec: dict, base_dir: Path, slide_asset_dir: Path, default_slide_pt: list[float] | None) -> dict:
    idx = int(slide_spec["index"])
    resolve = lambda p: (base_dir / p).resolve()
    source_path = resolve(slide_spec["source"])
    with Image.open(source_path) as im:
        require(im.format == "PNG" and im.mode in ("RGB", "RGBA"), f"Slide {idx} source must be RGB(A) PNG")
        source = im.convert("RGBA")
        metadata = im.info.copy()
    w_px, h_px = source.size

    if "slideSizePt" in slide_spec:
        w_pt, h_pt = [float(v) for v in slide_spec["slideSizePt"]]
    elif default_slide_pt is not None:
        w_pt, h_pt = [float(v) for v in default_slide_pt]
    else:
        w_pt, h_pt = w_px * 72.0 / 216.0, h_px * 72.0 / 216.0
    require(w_pt > 0 and h_pt > 0, f"Invalid slideSizePt on slide {idx}")

    # Validate backToFront and entries
    order = slide_spec["backToFront"]
    entries_map: dict[str, dict | None] = {}
    for key in order:
        require(isinstance(key, str) and key, f"Empty layer ID on slide {idx}")
        require(key not in entries_map, f"Duplicate ID in backToFront on slide {idx}: {key}")
        entries_map[key] = None
    for entry in slide_spec["entries"]:
        key = entry["id"]
        require(key in entries_map and entries_map[key] is None, f"Unexpected or repeated entry on slide {idx}: {key}")
        require(entry["type"] in ("object", "shape", "text_block", "table"), f"Invalid type for {key}")
        require(isinstance(entry["name"], str) and entry["name"].strip(), f"Missing name for {key}")
        entries_map[key] = entry
    require(entries_map and all(entries_map.values()), f"Mismatch between backToFront and entries on slide {idx}")

    indexes = {key: i for i, key in enumerate(order)}
    targets: dict[str, list[str]] = {}
    for edge in slide_spec.get("occludes", []):
        front, behind = edge["front"], edge["behind"]
        require(
            front in entries_map and behind in entries_map
            and indexes[front] > indexes[behind]
            and entries_map[behind]["type"] == "object",
            f"Invalid occlusion edge on slide {idx}: {front} -> {behind}",
        )
        fronts = targets.setdefault(behind, [])
        require(front not in fronts, f"Duplicate occlusion edge: {front} -> {behind}")
        fronts.append(front)

    # Collect visible masks & check foreground union
    masks: dict[str, Image.Image] = {}
    fg_union = Image.new("L", (w_px, h_px), 0)
    input_hashes = {str(source_path): digest(source_path)}
    for key, entry in entries_map.items():
        if "visibleMask" in entry and entry["visibleMask"]:
            m_path = resolve(entry["visibleMask"])
            m = aligned_asset(m_path, (w_px, h_px), "L")
            require(m.getbbox() is not None, f"Empty visibleMask: {key}")
            masks[key] = m
            input_hashes[str(m_path)] = digest(m_path)
            fg_union = ImageChops.lighter(fg_union, m)
        elif entry["type"] == "object" and not entry.get("assetPath"):
            raise ValueError(f"Object entry '{key}' must specify visibleMask or assetPath")

    slide_asset_dir.mkdir(parents=True, exist_ok=True)
    bg_spec = slide_spec["background"]
    bg_mode = bg_spec["mode"]
    require(bg_mode in ("solid", "image"), f"Unsupported background mode on slide {idx}: {bg_mode}")

    if bg_mode == "solid":
        require(is_hex6(bg_spec["color"]), f"Invalid solid background color on slide {idx}")
        bg_out = {"mode": "solid", "color": bg_spec["color"].upper()}
    else:
        repair_mask_path = resolve(bg_spec["repairMask"]) if bg_spec.get("repairMask") else None
        if repair_mask_path:
            repair = aligned_asset(repair_mask_path, (w_px, h_px), "L")
            if fg_union.getbbox() is not None:
                require(
                    not ImageChops.subtract(binary(fg_union), binary(repair)).getbbox(),
                    f"Slide {idx} background repairMask must cover all foreground visibleMasks",
                )
            input_hashes[str(repair_mask_path)] = digest(repair_mask_path)
        else:
            repair = None

        if bg_spec.get("path"):
            bg_src = resolve(bg_spec["path"])
            bg_img = aligned_asset(bg_src, (w_px, h_px), "RGBA")
            input_hashes[str(bg_src)] = digest(bg_src)
        elif bg_spec.get("sourceCandidate"):
            require(repair is not None, f"Slide {idx} sourceCandidate requires repairMask")
            cand_path = resolve(bg_spec["sourceCandidate"])
            cand_img = aligned_asset(cand_path, (w_px, h_px), "RGBA")
            bg_img = Image.composite(cand_img, source, repair)
            input_hashes[str(cand_path)] = digest(cand_path)
        else:
            raise ValueError(f"Slide {idx} image background needs path or sourceCandidate+repairMask")

        bg_saved = slide_asset_dir / "background.png"
        opts = {k: metadata[k] for k in ("icc_profile", "dpi") if metadata.get(k)}
        bg_img.save(bg_saved, format="PNG", **opts)
        bg_out = {"mode": "image", "path": str(bg_saved), "sha256": digest(bg_saved)}

    used_candidates: set[str] = set()
    used_jobs: set[str] = set()
    generated: list[dict] = []
    layers_out: list[dict] = []

    for i, key in enumerate(order, 1):
        entry = entries_map[key]
        etype = entry["type"]

        if etype == "object":
            if entry.get("assetPath") and key not in targets:
                asset_path = resolve(entry["assetPath"])
                asset = aligned_asset(asset_path, (w_px, h_px), "RGBA")
                input_hashes[str(asset_path)] = digest(asset_path)
            elif key in targets:
                vis_mask = masks[key]
                comp = entry["completion"]
                full_path = resolve(comp["path"])
                job, provenance = comp["taskId"], comp["provenance"]
                require(isinstance(job, str) and job.strip() and isinstance(provenance, str) and provenance.strip(),
                        f"Missing completion taskId/provenance for {key}")
                asset = aligned_asset(full_path, (w_px, h_px), "RGBA")
                asset_identity = hashlib.sha256(asset.tobytes() + f"{asset.size}".encode("ascii")).hexdigest()
                require(asset_identity not in used_candidates and job not in used_jobs,
                        f"Completion candidate or taskId reused: {key}")
                used_candidates.add(asset_identity)
                used_jobs.add(job)

                cand_alpha = asset.getchannel("A")
                support = Image.new("L", (w_px, h_px), 0)
                for front in targets[key]:
                    require(front in masks, f"Occluder '{front}' of '{key}' needs visibleMask for occlusion check")
                    support = ImageChops.lighter(support, masks[front])
                coverage = count_nonzero_mask(intersection(cand_alpha, vis_mask)) / max(1, count_nonzero_mask(vis_mask))
                require(coverage >= 0.90, f"Generated candidate misses visible outline ({coverage:.0%} < 90%): {key}")
                require(count_nonzero_mask(intersection(cand_alpha, support)) > 0,
                        f"Generated candidate has no pixels behind its occluders: {key}")
                input_hashes[str(full_path)] = digest(full_path)
                generated.append({"slide": idx, "object": key, "taskId": job, "provenance": provenance,
                                  "visibleCoverage": round(coverage, 4)})
            else:
                vis_mask = masks[key]
                require("completion" not in entry, f"Unoccluded object must not have completion: {key}")
                asset = source.copy()
                asset.putalpha(intersection(source.getchannel("A"), vis_mask))

            bounds = asset.getchannel("A").getbbox()
            require(bounds is not None, f"Object has no visible pixels: {key}")
            obj_path = slide_asset_dir / f"object-{i:02d}-{key}.png"
            opts = {k: metadata[k] for k in ("icc_profile", "dpi") if metadata.get(k)}
            asset.crop(bounds).save(obj_path, format="PNG", **opts)
            emu = px_box_to_emu(list(bounds), (w_px, h_px), (w_pt, h_pt))
            layers_out.append({
                "id": key,
                "type": "object",
                "name": entry["name"],
                "path": str(obj_path),
                "sha256": digest(obj_path),
                "boxPx": list(bounds),
                **emu,
            })

        elif etype == "shape":
            st = entry["shapeType"]
            require(st == "line" or st in SHAPE_MAP, f"Unsupported shapeType '{st}' in {key}")
            box = validate_box(entry["boxPx"], (w_px, h_px), key, allow_line=(st == "line"))
            fill_color = entry.get("fillColor", "FFFFFF")
            require(fill_color == "none" or is_hex6(fill_color), f"Invalid fillColor in {key}")
            line_color = entry.get("lineColor", "none")
            require(line_color == "none" or is_hex6(line_color), f"Invalid lineColor in {key}")
            fill_opacity = float(entry.get("fillOpacity", 100))
            line_opacity = float(entry.get("lineOpacity", 100))
            require(0 <= fill_opacity <= 100 and 0 <= line_opacity <= 100, f"Invalid opacity in {key}")

            shape_item = {
                "id": key,
                "type": "shape",
                "name": entry["name"],
                "shapeType": st,
                "boxPx": box,
                **px_box_to_emu(box, (w_px, h_px), (w_pt, h_pt)),
                "fillColor": fill_color.upper() if fill_color != "none" else "none",
                "fillOpacity": fill_opacity,
                "lineColor": line_color.upper() if line_color != "none" else "none",
                "lineWidthPt": float(entry.get("lineWidthPt", 1.0)),
                "lineOpacity": line_opacity,
                "cornerRadius": entry.get("cornerRadius"),
                "valign": entry.get("valign", "middle"),
            }
            if "paragraphs" in entry or "text" in entry:
                shape_item["paragraphs"] = normalize_paragraphs(entry)
            layers_out.append(shape_item)

        elif etype == "text_block":
            box = validate_box(entry["boxPx"], (w_px, h_px), key)
            valign = entry.get("valign", "top")
            require(valign in VALIGN_MAP, f"Invalid valign in {key}")
            margin = entry.get("marginPt", [0, 0, 0, 0])
            require(isinstance(margin, list) and len(margin) == 4 and all(is_num(v) for v in margin),
                    f"Invalid marginPt in {key}")
            layers_out.append({
                "id": key,
                "type": "text_block",
                "name": entry["name"],
                "boxPx": box,
                **px_box_to_emu(box, (w_px, h_px), (w_pt, h_pt)),
                "valign": valign,
                "wordWrap": bool(entry.get("wordWrap", True)),
                "marginPt": [float(v) for v in margin],
                "paragraphs": normalize_paragraphs(entry),
            })

        elif etype == "table":
            box = validate_box(entry["boxPx"], (w_px, h_px), key)
            cells = entry["cells"]
            require(isinstance(cells, list) and len(cells) > 0 and isinstance(cells[0], list) and len(cells[0]) > 0,
                    f"Invalid table cells in {key}")
            rows, cols = len(cells), len(cells[0])
            require(all(len(r) == cols for r in cells), f"Inconsistent column counts in table {key}")
            sx, sy = w_pt / w_px, h_pt / h_px
            col_widths_emu = (
                [int(round(Pt(float(w) * sx))) for w in entry["colWidthsPx"]]
                if "colWidthsPx" in entry else None
            )
            row_heights_emu = (
                [int(round(Pt(float(h) * sy))) for h in entry["rowHeightsPx"]]
                if "rowHeightsPx" in entry else None
            )
            layers_out.append({
                "id": key,
                "type": "table",
                "name": entry["name"],
                "boxPx": box,
                **px_box_to_emu(box, (w_px, h_px), (w_pt, h_pt)),
                "rows": rows,
                "cols": cols,
                "colWidthsEmu": col_widths_emu,
                "rowHeightsEmu": row_heights_emu,
                "cells": cells,
            })

    return {
        "index": idx,
        "source": str(source_path),
        "sourceSizePx": [w_px, h_px],
        "slideSizePt": [w_pt, h_pt],
        "slideSizeEmu": [int(round(Pt(w_pt))), int(round(Pt(h_pt)))],
        "background": bg_out,
        "layers": layers_out,
        "inputSha256": input_hashes,
        "generated": generated,
    }


def cmd_prepare(args: argparse.Namespace) -> None:
    scene = read_json(args.scene)
    slides_in = scene.get("slides", [scene])
    default_pt = scene.get("slideSizePt")
    if args.assets.exists() and any(args.assets.iterdir()):
        raise FileExistsError(f"Asset dir must be empty or nonexistent: {args.assets}")
    args.assets.mkdir(parents=True, exist_ok=True)

    prepared_slides = []
    all_generated = []
    for s in slides_in:
        s_idx = int(s["index"])
        p_slide = prepare_slide(s, args.scene.parent, args.assets / f"slide-{s_idx:02d}", default_pt)
        prepared_slides.append(p_slide)
        all_generated.extend(p_slide["generated"])

    design = {
        "slideSizePt": prepared_slides[0]["slideSizePt"],
        "slideSizeEmu": prepared_slides[0]["slideSizeEmu"],
        "slides": prepared_slides,
        "generated": all_generated,
    }
    write_json(args.design, design)
    print(json.dumps({
        "prepared": True,
        "design": str(args.design),
        "slides": len(prepared_slides),
        "generatedCount": len(all_generated),
    }, ensure_ascii=False))


def set_fill_alpha(fill_elem, opacity_pct: float) -> None:
    if opacity_pct >= 99.9:
        return
    srgb = fill_elem.find(qn("a:solidFill") + "/" + qn("a:srgbClr"))
    if srgb is not None:
        val = int(round(max(0.0, min(100.0, opacity_pct)) * 1000))
        srgb.append(parse_xml(f'<a:alpha {nsdecls("a")} val="{val}"/>'))


def write_paragraphs(tf, paragraphs: list[dict]) -> None:
    for idx, p_data in enumerate(paragraphs):
        p = tf.paragraphs[0] if idx == 0 else tf.add_paragraph()
        p.alignment = ALIGN_MAP[p_data["align"]]
        if p_data.get("lineSpacing") is not None:
            p.line_spacing = float(p_data["lineSpacing"])
        if p_data.get("spaceBeforePt") is not None:
            p.space_before = Pt(float(p_data["spaceBeforePt"]))
        if p_data.get("spaceAfterPt") is not None:
            p.space_after = Pt(float(p_data["spaceAfterPt"]))
        if p_data.get("bullet"):
            pPr = p._p.get_or_add_pPr()
            pPr.append(parse_xml(f'<a:buChar {nsdecls("a")} char="•"/>'))
        for r_data in p_data["runs"]:
            r = p.add_run()
            r.text = r_data["text"]
            r.font.size = Pt(float(r_data["sizePt"]))
            r.font.color.rgb = RGBColor.from_string(r_data["color"])
            r.font.bold = bool(r_data["bold"])
            r.font.italic = bool(r_data["italic"])
            r.font.underline = bool(r_data["underline"])
            if r_data.get("font"):
                r.font.name = r_data["font"]
                rPr = r._r.get_or_add_rPr()
                if rPr.find(qn("a:ea")) is None:
                    rPr.append(parse_xml(f'<a:ea {nsdecls("a")} typeface="{r_data["font"]}"/>'))


def cmd_build(args: argparse.Namespace) -> None:
    require(not args.output.exists() and args.output.suffix.lower() == ".pptx",
            f"Choose a new .pptx output path: {args.output}")
    design = read_json(args.design)

    for s in design["slides"]:
        for path_str, expected_hash in s["inputSha256"].items():
            require(digest(Path(path_str)) == expected_hash, f"Input changed since prepare: {path_str}")
        if s["background"]["mode"] == "image":
            require(digest(Path(s["background"]["path"])) == s["background"]["sha256"], "Background changed")
        for layer in s["layers"]:
            if layer["type"] == "object":
                require(digest(Path(layer["path"])) == layer["sha256"], f"Asset changed: {layer['path']}")

    prs = Presentation()
    prs.slide_width = Emu(design["slideSizeEmu"][0])
    prs.slide_height = Emu(design["slideSizeEmu"][1])
    blank_layout = next(
        (l for l in prs.slide_layouts if l.name.lower() == "blank"),
        min(prs.slide_layouts, key=lambda l: len(l.placeholders)),
    )

    for s in design["slides"]:
        slide = prs.slides.add_slide(blank_layout)
        for ph in list(slide.placeholders):
            sp = ph._element
            sp.getparent().remove(sp)
        bg = s["background"]
        if bg["mode"] == "solid":
            fill = slide.background.fill
            fill.solid()
            fill.fore_color.rgb = RGBColor.from_string(bg["color"])
        else:
            bg_shape = slide.shapes.add_picture(
                bg["path"], Emu(0), Emu(0), width=prs.slide_width, height=prs.slide_height
            )
            bg_shape.name = "Background"

        for layer in s["layers"]:
            ltype = layer["type"]
            if ltype == "object":
                pic = slide.shapes.add_picture(
                    layer["path"],
                    Emu(layer["leftEmu"]),
                    Emu(layer["topEmu"]),
                    width=Emu(layer["widthEmu"]),
                    height=Emu(layer["heightEmu"]),
                )
                pic.name = layer["name"]

            elif ltype == "shape":
                if layer["shapeType"] == "line":
                    x1 = Emu(layer["leftEmu"])
                    y1 = Emu(layer["topEmu"])
                    x2 = Emu(layer["leftEmu"] + layer["widthEmu"])
                    y2 = Emu(layer["topEmu"] + layer["heightEmu"])
                    shp = slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, x1, y1, x2, y2)
                else:
                    shp = slide.shapes.add_shape(
                        SHAPE_MAP[layer["shapeType"]],
                        Emu(layer["leftEmu"]),
                        Emu(layer["topEmu"]),
                        Emu(layer["widthEmu"]),
                        Emu(layer["heightEmu"]),
                    )
                    if layer["shapeType"] == "round_rect" and layer.get("cornerRadius") is not None:
                        shp.adjustments[0] = float(layer["cornerRadius"])
                    if layer["fillColor"] == "none":
                        shp.fill.background()
                    else:
                        shp.fill.solid()
                        shp.fill.fore_color.rgb = RGBColor.from_string(layer["fillColor"])
                        set_fill_alpha(shp._element.spPr, layer["fillOpacity"])

                if layer["lineColor"] == "none":
                    shp.line.fill.background()
                else:
                    shp.line.color.rgb = RGBColor.from_string(layer["lineColor"])
                    shp.line.width = Pt(layer["lineWidthPt"])
                shp.shadow.inherit = False
                shp.name = layer["name"]

                if "paragraphs" in layer and layer["shapeType"] != "line":
                    tf = shp.text_frame
                    tf.word_wrap = True
                    tf.vertical_anchor = VALIGN_MAP[layer.get("valign", "middle")]
                    write_paragraphs(tf, layer["paragraphs"])

            elif ltype == "text_block":
                tb = slide.shapes.add_textbox(
                    Emu(layer["leftEmu"]),
                    Emu(layer["topEmu"]),
                    Emu(layer["widthEmu"]),
                    Emu(layer["heightEmu"]),
                )
                tb.name = layer["name"]
                tf = tb.text_frame
                tf.word_wrap = bool(layer["wordWrap"])
                tf.auto_size = MSO_AUTO_SIZE.NONE
                tf.vertical_anchor = VALIGN_MAP[layer["valign"]]
                m = layer["marginPt"]
                tf.margin_left = Pt(m[0])
                tf.margin_top = Pt(m[1])
                tf.margin_right = Pt(m[2])
                tf.margin_bottom = Pt(m[3])
                write_paragraphs(tf, layer["paragraphs"])

            elif ltype == "table":
                tbl_shp = slide.shapes.add_table(
                    layer["rows"],
                    layer["cols"],
                    Emu(layer["leftEmu"]),
                    Emu(layer["topEmu"]),
                    Emu(layer["widthEmu"]),
                    Emu(layer["heightEmu"]),
                )
                tbl_shp.name = layer["name"]
                tbl = tbl_shp.table
                if layer.get("colWidthsEmu"):
                    for j, cw in enumerate(layer["colWidthsEmu"]):
                        tbl.columns[j].width = Emu(cw)
                if layer.get("rowHeightsEmu"):
                    for i, rh in enumerate(layer["rowHeightsEmu"]):
                        tbl.rows[i].height = Emu(rh)
                for r_idx, row_cells in enumerate(layer["cells"]):
                    for c_idx, c_data in enumerate(row_cells):
                        cell = tbl.cell(r_idx, c_idx)
                        if c_data.get("fillColor") and is_hex6(c_data["fillColor"]):
                            cell.fill.solid()
                            cell.fill.fore_color.rgb = RGBColor.from_string(c_data["fillColor"].upper())
                        cell.vertical_anchor = VALIGN_MAP[c_data.get("valign", "middle")]
                        p = cell.text_frame.paragraphs[0]
                        p.alignment = ALIGN_MAP[c_data.get("align", "left")]
                        run = p.add_run()
                        run.text = str(c_data.get("text", ""))
                        run.font.size = Pt(float(c_data.get("sizePt", 12)))
                        run.font.color.rgb = RGBColor.from_string(c_data.get("color", "000000").upper())
                        run.font.bold = bool(c_data.get("bold", False))
                        if c_data.get("font"):
                            run.font.name = c_data["font"]

    args.output.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(args.output))
    print(json.dumps({"built": True, "output": str(args.output), "slides": len(prs.slides)}, ensure_ascii=False))


def cmd_verify(args: argparse.Namespace) -> None:
    design = read_json(args.design)
    prs = Presentation(str(args.pptx))
    require(abs(int(prs.slide_width) - design["slideSizeEmu"][0]) <= 200, "Slide width mismatch")
    require(abs(int(prs.slide_height) - design["slideSizeEmu"][1]) <= 200, "Slide height mismatch")
    require(len(prs.slides) == len(design["slides"]), f"Slide count mismatch: {len(prs.slides)} vs {len(design['slides'])}")

    total_shapes = 0
    for slide, s_plan in zip(prs.slides, design["slides"]):
        expected: list[dict] = []
        if s_plan["background"]["mode"] == "image":
            expected.append({
                "type": "background_image",
                "name": "Background",
                "path": s_plan["background"]["path"],
                "sha256": s_plan["background"]["sha256"],
                "leftEmu": 0,
                "topEmu": 0,
                "widthEmu": s_plan["slideSizeEmu"][0],
                "heightEmu": s_plan["slideSizeEmu"][1],
            })
        expected.extend(s_plan["layers"])

        shapes = list(slide.shapes)
        require(len(shapes) == len(expected),
                f"Slide {s_plan['index']} shape count differs: {len(shapes)} vs {len(expected)}")
        total_shapes += len(shapes)

        for shp, item in zip(shapes, expected):
            require(shp.name == item["name"], f"Unexpected shape name or order: {shp.name} != {item['name']}")
            if item["type"] in ("background_image", "object"):
                require(shp.shape_type == MSO_SHAPE_TYPE.PICTURE, f"Expected picture shape: {shp.name}")
                embedded_sha = hashlib.sha256(shp.image.blob).hexdigest()
                require(embedded_sha == item["sha256"], f"Embedded image bytes differ: {shp.name}")
                for attr in ("left", "top", "width", "height"):
                    actual = int(getattr(shp, attr))
                    exp_v = int(item[f"{attr}Emu"])
                    require(abs(actual - exp_v) <= 2000, f"Bounds {attr} shifted for {shp.name}: {actual} vs {exp_v}")

            elif item["type"] == "text_block":
                require(shp.has_text_frame, f"Expected text frame: {shp.name}")
                exp_paras = ["".join(r["text"] for r in p["runs"]) for p in item["paragraphs"]]
                act_paras = [p.text for p in shp.text_frame.paragraphs]
                require(act_paras == exp_paras, f"Text mismatch in {shp.name}: {act_paras} != {exp_paras}")

            elif item["type"] == "shape":
                if "paragraphs" in item and item["shapeType"] != "line":
                    exp_paras = ["".join(r["text"] for r in p["runs"]) for p in item["paragraphs"]]
                    act_paras = [p.text for p in shp.text_frame.paragraphs]
                    require(act_paras == exp_paras, f"Shape text mismatch in {shp.name}")

            elif item["type"] == "table":
                require(shp.has_table, f"Expected table shape: {shp.name}")
                tbl = shp.table
                require(len(tbl.rows) == item["rows"] and len(tbl.columns) == item["cols"],
                        f"Table grid mismatch in {shp.name}")
                for r_i, row_cells in enumerate(item["cells"]):
                    for c_i, c_data in enumerate(row_cells):
                        require(tbl.cell(r_i, c_i).text == str(c_data.get("text", "")),
                                f"Table cell ({r_i},{c_i}) mismatch in {shp.name}")

    print(json.dumps({
        "passed": True,
        "slides": len(prs.slides),
        "shapes": total_shapes,
        "generated": design["generated"],
    }, ensure_ascii=False))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_prep = sub.add_parser("prepare", help="Validate deck_scene.json and stage verified PPTX assets")
    p_prep.add_argument("scene", type=Path)
    p_prep.add_argument("assets", type=Path)
    p_prep.add_argument("design", type=Path)
    p_prep.set_defaults(func=cmd_prepare)

    p_build = sub.add_parser("build", help="Assemble editable .pptx from design.json")
    p_build.add_argument("design", type=Path)
    p_build.add_argument("output", type=Path)
    p_build.set_defaults(func=cmd_build)

    p_ver = sub.add_parser("verify", help="Independently read back .pptx and verify layers, pixels, and text")
    p_ver.add_argument("design", type=Path)
    p_ver.add_argument("pptx", type=Path)
    p_ver.set_defaults(func=cmd_verify)

    args = parser.parse_args()
    try:
        args.func(args)
    except (OSError, ValueError, KeyError, TypeError, FileExistsError) as exc:
        parser.exit(1, f"{args.cmd}: {exc}\n")


if __name__ == "__main__":
    main()
