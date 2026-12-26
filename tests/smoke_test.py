"""End-to-end smoke test for pdf-layer-to-ppt pipeline using synthetic flattened + native PDF pages."""

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import pymupdf as fitz
from PIL import Image, ImageDraw

ROOT_DIR = Path(__file__).resolve().parents[1]
SKILL_DIR = ROOT_DIR if (ROOT_DIR / "scripts").is_dir() else ROOT_DIR / "pdf-layer-to-ppt"
SCRIPTS = SKILL_DIR / "scripts"
PY = sys.executable


def run(cmd: list[str]) -> str:
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(
            f"Command failed ({proc.returncode}): {' '.join(cmd)}\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    return proc.stdout


def build_synthetic_pdf(pdf_path: Path, full_hero_path: Path, badge_path: Path) -> None:
    w, h = 1920, 1080
    bg = Image.new("RGB", (w, h))
    px = bg.load()
    for y in range(h):
        r = int(15 + (30 - 15) * y / h)
        g = int(23 + (41 - 23) * y / h)
        b = int(42 + (78 - 42) * y / h)
        for x in range(w):
            px[x, y] = (r, g, b)

    # Full hero circle on transparent canvas (ground truth occluded object)
    hero_rgba = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    hd = ImageDraw.Draw(hero_rgba)
    hd.ellipse([1100, 260, 1700, 860], fill=(249, 115, 22, 255), outline=(255, 255, 255, 255), width=8)
    hero_rgba.save(full_hero_path)

    # Unoccluded diamond icon asset for assetPath test
    badge_rgba = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    bd = ImageDraw.Draw(badge_rgba)
    bd.polygon([(1450, 110), (1510, 165), (1450, 220), (1390, 165)], fill=(56, 189, 248, 255))
    badge_rgba.save(badge_path)

    # Composite onto page, then place an occluding card + simulated flattened text bars
    composed = bg.convert("RGBA")
    composed.alpha_composite(hero_rgba)
    composed.alpha_composite(badge_rgba)
    cd = ImageDraw.Draw(composed)
    cd.rounded_rectangle([120, 220, 1280, 920], radius=24, fill=(255, 255, 255, 255), outline=(226, 232, 240, 255), width=3)
    cd.rectangle([160, 110, 860, 170], fill=(248, 250, 252, 255))
    cd.rectangle([180, 300, 920, 360], fill=(15, 23, 42, 255))
    cd.rectangle([180, 420, 1080, 470], fill=(71, 85, 105, 255))

    flat_png = pdf_path.with_suffix(".flat.png")
    composed.convert("RGB").save(flat_png)

    doc = fitz.open()
    p1 = doc.new_page(width=960, height=540)
    p1.insert_image(fitz.Rect(0, 0, 960, 540), filename=str(flat_png))

    p2 = doc.new_page(width=960, height=540)
    p2.insert_text((72, 90), "Native Vector Slide Title", fontsize=28, color=(0.06, 0.09, 0.16))
    p2.insert_text((72, 160), "This page contains real extractable PDF text streams.", fontsize=16, color=(0.2, 0.25, 0.33))
    doc.save(pdf_path)
    flat_png.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo-out", type=Path, default=None, help="Optional path to save visual demo triptych")
    args = parser.parse_args()

    doc_res = json.loads(run([PY, str(SCRIPTS / "doctor.py"), "--mode", "basic"]))
    assert doc_res["basicReady"] is True, doc_res

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        pdf_path = root / "sample.pdf"
        full_hero = root / "hero-complete.png"
        badge_path = root / "badge-asset.png"
        build_synthetic_pdf(pdf_path, full_hero, badge_path)

        work = root / "work"
        preflight_out = json.loads(run([PY, str(SCRIPTS / "preflight.py"), str(pdf_path), str(work), "--dpi", "144"]))
        assert preflight_out["totalPages"] == 2
        assert preflight_out["pages"][0]["mode"] == "flattened", preflight_out
        assert preflight_out["pages"][1]["mode"] == "native", preflight_out

        page1_png = Path(preflight_out["pages"][0]["pngPath"])
        hero_mask = work / "hero-visible.png"
        run([
            PY, str(SCRIPTS / "segment.py"), "grabcut",
            str(page1_png), str(hero_mask),
            "--box", "1280,250,1715,870",
            "--fg-points", "1450,560;1550,560",
            "--bg-points", "1270,560;1690,270;1690,850",
            "--feather", "0",
        ])

        card_mask = work / "card-mask.png"
        run([PY, str(SCRIPTS / "segment.py"), "rect-mask", str(page1_png), str(card_mask), "--box", "120,220,1280,920", "--radius", "24", "--dilate", "4"])

        title_mask = work / "title-mask.png"
        run([PY, str(SCRIPTS / "segment.py"), "rect-mask", str(page1_png), str(title_mask), "--box", "150,100,870,180", "--dilate", "5"])

        badge_mask = work / "badge-mask.png"
        run([PY, str(SCRIPTS / "segment.py"), "poly-mask", str(page1_png), str(badge_mask), "--points", "1450,110;1510,165;1450,220;1390,165", "--dilate", "3"])

        repair_mask = work / "repair-mask.png"
        run([PY, str(SCRIPTS / "segment.py"), "union-mask", str(repair_mask), str(hero_mask), str(card_mask), str(title_mask), str(badge_mask), "--dilate", "4"])

        clean_bg = work / "background-rgba.png"
        inpaint_res = json.loads(run([PY, str(SCRIPTS / "repair_bg.py"), "inpaint", str(page1_png), str(repair_mask), str(clean_bg), "--method", "auto"]))
        assert inpaint_res["components"] >= 1

        # Also test hband horizontal gradient band repair + crop-for-edit + composite + extract-alpha
        hband_bg = work / "hband-check.png"
        run([PY, str(SCRIPTS / "repair_bg.py"), "inpaint", str(page1_png), str(title_mask), str(hband_bg), "--method", "hband", "--region", "100,80,1200,200"])

        crop_png = work / "crop.png"
        run([PY, str(SCRIPTS / "repair_bg.py"), "crop-for-edit", str(page1_png), str(title_mask), str(crop_png), "--pad", "32", "--guide-out", str(work / "crop-guide.png")])
        recomp_png = work / "recomp.png"
        run([PY, str(SCRIPTS / "repair_bg.py"), "composite", str(page1_png), str(crop_png), str(title_mask), str(recomp_png), "--meta", str(work / "crop.meta.json")])

        green_backdrop = work / "hero-green.png"
        with Image.open(full_hero) as im:
            gb = Image.new("RGBA", im.size, (0, 255, 0, 255))
            gb.alpha_composite(im)
            gb.convert("RGB").save(green_backdrop)
        extracted_hero = work / "hero-extracted-rgba.png"
        run([PY, str(SCRIPTS / "repair_bg.py"), "extract-alpha", str(green_backdrop), str(extracted_hero), "--bg-color", "00FF00"])

        scene = {
            "slideSizePt": [960, 540],
            "slides": [
                {
                    "index": 1,
                    "source": str(page1_png),
                    "background": {
                        "mode": "image",
                        "path": str(clean_bg),
                        "repairMask": str(repair_mask),
                    },
                    "backToFront": ["hero_circle", "badge_icon", "card_left", "diag_line", "title_main", "card_body"],
                    "occludes": [{"front": "card_left", "behind": "hero_circle"}],
                    "entries": [
                        {
                            "id": "hero_circle",
                            "type": "object",
                            "name": "主视觉圆环",
                            "visibleMask": str(hero_mask),
                            "completion": {
                                "path": str(extracted_hero),
                                "taskId": "smoke-hero-1",
                                "provenance": "extract-alpha-from-green",
                            },
                        },
                        {
                            "id": "badge_icon",
                            "type": "object",
                            "name": "菱形图标",
                            "assetPath": str(badge_path),
                        },
                        {
                            "id": "card_left",
                            "type": "shape",
                            "name": "左侧卡片",
                            "shapeType": "round_rect",
                            "boxPx": [120, 220, 1280, 920],
                            "fillColor": "FFFFFF",
                            "fillOpacity": 100,
                            "lineColor": "E2E8F0",
                            "lineWidthPt": 1.5,
                            "cornerRadius": 0.04,
                            "visibleMask": str(card_mask),
                        },
                        {
                            "id": "diag_line",
                            "type": "shape",
                            "name": "指示斜线",
                            "shapeType": "line",
                            "boxPx": [1280, 260, 1380, 180],
                            "fillColor": "none",
                            "lineColor": "38BDF8",
                            "lineWidthPt": 1.5,
                        },
                        {
                            "id": "title_main",
                            "type": "text_block",
                            "name": "顶部标题",
                            "visibleMask": str(title_mask),
                            "boxPx": [155, 105, 900, 180],
                            "paragraphs": [
                                {
                                    "align": "left",
                                    "runs": [{"text": "分层重建测试页", "font": "PingFang SC", "sizePt": 28, "color": "F8FAFC", "bold": True}],
                                }
                            ],
                        },
                        {
                            "id": "card_body",
                            "type": "text_block",
                            "name": "卡片正文",
                            "boxPx": [180, 290, 1120, 520],
                            "paragraphs": [
                                {"align": "left", "spaceAfterPt": 8, "runs": [{"text": "要点标题", "sizePt": 20, "color": "0F172A", "bold": True}]},
                                {"align": "left", "bullet": True, "runs": [{"text": "段落级可编辑文本验证", "sizePt": 14, "color": "475569"}]},
                            ],
                        },
                    ],
                },
                {
                    "index": 2,
                    "source": preflight_out["pages"][1]["pngPath"],
                    "background": {"mode": "solid", "color": "FFFFFF"},
                    "backToFront": ["p2_title", "p2_body", "p2_table"],
                    "occludes": [],
                    "entries": [
                        {"id": "p2_title", "type": "text_block", "name": "第二页标题", "boxPx": [140, 110, 1200, 220], "text": "Native Vector Slide Title", "sizePt": 28, "color": "0F172A"},
                        {"id": "p2_body", "type": "text_block", "name": "第二页正文", "boxPx": [140, 270, 1400, 380], "text": "This page contains real extractable PDF text streams.", "sizePt": 16, "color": "334155"},
                        {
                            "id": "p2_table",
                            "type": "table",
                            "name": "数据表格",
                            "boxPx": [140, 420, 1500, 820],
                            "colWidthsPx": [460, 450, 450],
                            "rowHeightsPx": [140, 260],
                            "cells": [
                                [
                                    {"text": "维度", "bold": True, "fillColor": "1E293B", "color": "FFFFFF", "sizePt": 14, "align": "center"},
                                    {"text": "原方案", "bold": True, "fillColor": "1E293B", "color": "FFFFFF", "sizePt": 14, "align": "center"},
                                    {"text": "新方案", "bold": True, "fillColor": "1E293B", "color": "FFFFFF", "sizePt": 14, "align": "center"},
                                ],
                                [
                                    {"text": "可编辑性", "fillColor": "F8FAFC", "color": "0F172A", "sizePt": 13},
                                    {"text": "整页死图", "fillColor": "F8FAFC", "color": "475569", "sizePt": 13},
                                    {"text": "分层可改", "fillColor": "EFF6FF", "color": "2563EB", "sizePt": 13, "bold": True},
                                ],
                            ],
                        },
                    ],
                },
            ],
        }
        scene_path = work / "deck_scene.json"
        scene_path.write_text(json.dumps(scene, ensure_ascii=False, indent=2), encoding="utf-8")

        design_path = work / "design.json"
        pptx_path = root / "out.pptx"
        run([PY, str(SCRIPTS / "reconstruct_pptx.py"), "prepare", str(scene_path), str(work / "assets"), str(design_path)])
        run([PY, str(SCRIPTS / "reconstruct_pptx.py"), "build", str(design_path), str(pptx_path)])
        verify_res = json.loads(run([PY, str(SCRIPTS / "reconstruct_pptx.py"), "verify", str(design_path), str(pptx_path)]))
        assert verify_res["passed"] is True and verify_res["slides"] == 2

        preview_res = json.loads(run([PY, str(SCRIPTS / "render_preview.py"), str(pptx_path), str(work / "pages"), str(work / "preview"), "--engine", "composite", "--design", str(design_path)]))
        assert len(preview_res["pages"]) == 2

        if args.demo_out:
            # Build a clean side-by-side synthetic demo: Left = flattened input, Right = moved card + completed circle + preserved badge & title
            args.demo_out.parent.mkdir(parents=True, exist_ok=True)
            with Image.open(page1_png) as p1_im, Image.open(clean_bg) as bg_im, Image.open(extracted_hero) as hero_im, Image.open(badge_path) as b_im:
                left = p1_im.convert("RGB")
                right_rgba = bg_im.convert("RGBA")
                right_rgba.alpha_composite(hero_im.convert("RGBA"))
                right_rgba.alpha_composite(b_im.convert("RGBA"), (60, -10))
                # Shift the occluding card left & down to demonstrate completed circle underneath!
                rd = ImageDraw.Draw(right_rgba)
                rd.rectangle([160, 110, 860, 170], fill=(248, 250, 252, 255))
                rd.rounded_rectangle([60, 320, 1020, 960], radius=24, fill=(255, 255, 255, 255), outline=(59, 130, 246, 255), width=4)
                rd.rectangle([110, 390, 760, 445], fill=(15, 23, 42, 255))
                rd.rectangle([110, 490, 900, 535], fill=(71, 85, 105, 255))
                right = right_rgba.convert("RGB")

                pw, ph = 960, 540
                canvas = Image.new("RGB", (pw * 2 + 24, ph + 16), (24, 24, 27))
                canvas.paste(left.resize((pw, ph), Image.Resampling.LANCZOS), (8, 8))
                canvas.paste(right.resize((pw, ph), Image.Resampling.LANCZOS), (pw + 16, 8))
                canvas.save(args.demo_out)

        print(json.dumps({"smoke_test": "PASSED", "doctor": doc_res["basicReady"], "verify": verify_res}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
