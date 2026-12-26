"""Render reconstructed PPTX (or dry composite from design.json) and create visual diff reports."""

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pymupdf as fitz
import numpy as np
from PIL import Image, ImageChops, ImageDraw


def render_via_soffice(pptx: Path, out_dir: Path, target_sizes: list[tuple[int, int]]) -> list[Path]:
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        raise RuntimeError("LibreOffice (soffice) not found")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        env = {"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"}
        if sys.platform == "darwin":
            conf = root / "fonts.conf"
            conf.write_text(
                "<fontconfig><dir>/System/Library/Fonts</dir><dir>/Library/Fonts</dir>"
                "<dir>~/Library/Fonts</dir><cachedir prefix='xdg'>fontconfig</cachedir></fontconfig>",
                encoding="utf-8",
            )
            env.update(FONTCONFIG_FILE=str(conf), FONTCONFIG_PATH=str(root), XDG_CACHE_HOME=str(root / "cache"))
        subprocess.run(
            [soffice, f"-env:UserInstallation={(root / 'profile').as_uri()}", "--headless",
             "--convert-to", "pdf", "--outdir", str(root), str(pptx)],
            check=True, env=env, timeout=180,
        )
        pdf_path = root / f"{pptx.stem}.pdf"
        return pdf_to_pngs(pdf_path, out_dir, target_sizes)


def render_via_powerpoint(pptx: Path, out_dir: Path, target_sizes: list[tuple[int, int]]) -> list[Path]:
    if sys.platform != "darwin" or not Path("/Applications/Microsoft PowerPoint.app").exists():
        raise RuntimeError("Microsoft PowerPoint.app is not available")
    with tempfile.TemporaryDirectory() as td:
        pdf_path = Path(td) / f"{pptx.stem}.pdf"
        script = f'''
set srcFile to POSIX file "{pptx.resolve()}"
set dstFile to POSIX file "{pdf_path.resolve()}"
tell application "Microsoft PowerPoint"
    open srcFile
    set pres to active presentation
    save pres in dstFile as save as PDF file
    close pres saving no
end tell
'''
        subprocess.run(["osascript", "-e", script], check=True, timeout=180)
        return pdf_to_pngs(pdf_path, out_dir, target_sizes)


def pdf_to_pngs(pdf_path: Path, out_dir: Path, target_sizes: list[tuple[int, int]]) -> list[Path]:
    doc = fitz.open(pdf_path)
    out_paths: list[Path] = []
    for i, page in enumerate(doc):
        w_t, h_t = target_sizes[i] if i < len(target_sizes) else (1920, 1080)
        sx = w_t / float(page.rect.width)
        sy = h_t / float(page.rect.height)
        pix = page.get_pixmap(matrix=fitz.Matrix(sx, sy), alpha=False)
        im = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        if im.size != (w_t, h_t):
            im = im.resize((w_t, h_t), Image.Resampling.LANCZOS)
        dest = out_dir / f"rendered-{i + 1:02d}.png"
        im.save(dest)
        out_paths.append(dest)
    return out_paths


def hex_to_rgba(hex_str: str, opacity: float = 100.0) -> tuple[int, int, int, int]:
    h = hex_str.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), int(round(opacity * 2.55)))


def render_via_composite(design_path: Path, out_dir: Path) -> list[Path]:
    design = json.loads(design_path.read_text(encoding="utf-8"))
    out_paths: list[Path] = []
    for s in design["slides"]:
        w_px, h_px = s["sourceSizePx"]
        w_pt, h_pt = s["slideSizePt"]
        px_per_pt_x, px_per_pt_y = w_px / w_pt, h_px / h_pt

        bg = s["background"]
        if bg["mode"] == "solid":
            canvas = Image.new("RGBA", (w_px, h_px), hex_to_rgba(bg["color"], 100.0))
        else:
            with Image.open(bg["path"]) as im:
                canvas = im.convert("RGBA").resize((w_px, h_px), Image.Resampling.LANCZOS)

        for layer in s["layers"]:
            lt = layer["type"]
            if lt == "object":
                with Image.open(layer["path"]) as obj_im:
                    obj = obj_im.convert("RGBA")
                x1, y1, _, _ = layer["boxPx"]
                canvas.alpha_composite(obj, (x1, y1))
            elif lt == "shape":
                overlay = Image.new("RGBA", (w_px, h_px), (0, 0, 0, 0))
                draw = ImageDraw.Draw(overlay)
                x1, y1, x2, y2 = layer["boxPx"]
                fill = hex_to_rgba(layer["fillColor"], layer["fillOpacity"]) if layer["fillColor"] != "none" else None
                outline = hex_to_rgba(layer["lineColor"], layer["lineOpacity"]) if layer["lineColor"] != "none" else None
                lw = max(1, int(round(layer["lineWidthPt"] * px_per_pt_x))) if outline else 0
                st = layer["shapeType"]
                if st == "line":
                    draw.line([(x1, y1), (x2, y2)], fill=outline or (0, 0, 0, 255), width=max(1, lw))
                elif st == "oval":
                    draw.ellipse([x1, y1, x2, y2], fill=fill, outline=outline, width=lw)
                elif st == "round_rect":
                    r_frac = float(layer.get("cornerRadius") or 0.05)
                    rad = int(round(min(x2 - x1, y2 - y1) * r_frac))
                    draw.rounded_rectangle([x1, y1, x2, y2], radius=rad, fill=fill, outline=outline, width=lw)
                else:
                    draw.rectangle([x1, y1, x2, y2], fill=fill, outline=outline, width=lw)
                canvas = Image.alpha_composite(canvas, overlay)
            elif lt in ("text_block", "table"):
                overlay = Image.new("RGBA", (w_px, h_px), (0, 0, 0, 0))
                draw = ImageDraw.Draw(overlay)
                x1, y1, x2, y2 = layer["boxPx"]
                draw.rectangle([x1, y1, x2, y2], outline=(37, 99, 235, 160), width=max(1, round(px_per_pt_x)))
                canvas = Image.alpha_composite(canvas, overlay)

        dest = out_dir / f"rendered-{s['index']:02d}.png"
        canvas.convert("RGB").save(dest)
        out_paths.append(dest)
    return out_paths


def make_comparison(ref_path: Path, ren_path: Path, out_path: Path) -> dict:
    with Image.open(ref_path) as r_im, Image.open(ren_path) as p_im:
        ref = r_im.convert("RGB")
        ren = p_im.convert("RGB")
        if ren.size != ref.size:
            ren = ren.resize(ref.size, Image.Resampling.LANCZOS)

    diff = ImageChops.difference(ref, ren)
    diff_arr = np.asarray(diff, dtype=np.float32)
    mae = float(np.mean(diff_arr))
    heat_arr = np.clip(diff_arr * 3.0, 0, 255).astype(np.uint8)
    heat = Image.fromarray(heat_arr, mode="RGB")

    w, h = ref.size
    panel_w = min(960, w)
    panel_h = round(h * panel_w / w)
    sheet = Image.new("RGB", (panel_w * 3 + 24, panel_h + 16), (24, 24, 27))
    sheet.paste(ref.resize((panel_w, panel_h), Image.Resampling.LANCZOS), (6, 8))
    sheet.paste(ren.resize((panel_w, panel_h), Image.Resampling.LANCZOS), (panel_w + 12, 8))
    sheet.paste(heat.resize((panel_w, panel_h), Image.Resampling.LANCZOS), (panel_w * 2 + 18, 8))
    sheet.save(out_path, quality=92)
    return {"compare": str(out_path), "meanAbsDiff": round(mae, 3)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pptx", type=Path)
    parser.add_argument("ref_pages_dir", type=Path)
    parser.add_argument("out_dir", type=Path)
    parser.add_argument("--engine", choices=("auto", "soffice", "powerpoint", "composite"), default="auto")
    parser.add_argument("--design", type=Path, default=None, help="design.json (required for composite preview)")
    args = parser.parse_args()

    ref_pages = sorted(args.ref_pages_dir.glob("page-*.png"))
    if not ref_pages:
        raise FileNotFoundError(f"No page-*.png found in {args.ref_pages_dir}")
    target_sizes = []
    for p in ref_pages:
        with Image.open(p) as im:
            target_sizes.append(im.size)

    args.out_dir.mkdir(parents=True, exist_ok=True)
    used_engine = args.engine
    if args.engine == "soffice":
        rendered = render_via_soffice(args.pptx, args.out_dir, target_sizes)
    elif args.engine == "powerpoint":
        rendered = render_via_powerpoint(args.pptx, args.out_dir, target_sizes)
    elif args.engine == "composite":
        if not args.design:
            raise ValueError("--design is required for composite engine")
        rendered = render_via_composite(args.design, args.out_dir)
    else:
        if shutil.which("soffice") or shutil.which("libreoffice"):
            used_engine = "soffice"
            rendered = render_via_soffice(args.pptx, args.out_dir, target_sizes)
        elif args.design:
            used_engine = "composite"
            rendered = render_via_composite(args.design, args.out_dir)
        else:
            used_engine = "powerpoint"
            rendered = render_via_powerpoint(args.pptx, args.out_dir, target_sizes)

    comparisons = []
    for idx, (ref_p, ren_p) in enumerate(zip(ref_pages, rendered), 1):
        stats = make_comparison(ref_p, ren_p, args.out_dir / f"compare-{idx:02d}.png")
        comparisons.append({"page": idx, "rendered": str(ren_p), **stats})

    print(json.dumps({"engine": used_engine, "pages": comparisons}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
