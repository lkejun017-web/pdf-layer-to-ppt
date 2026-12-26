"""Preflight a PDF: classify each page, extract native text/image hints, and render PNGs."""

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pymupdf as fitz
from PIL import Image


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_pages(spec: str | None, total: int) -> list[int]:
    if not spec:
        return list(range(1, total + 1))
    chosen: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            start, end = int(a), int(b)
            if start < 1 or end > total or start > end:
                raise ValueError(f"Invalid page range {part} for {total}-page PDF")
            chosen.update(range(start, end + 1))
        else:
            p = int(part)
            if p < 1 or p > total:
                raise ValueError(f"Page {p} out of range 1..{total}")
            chosen.add(p)
    if not chosen:
        raise ValueError("No pages selected")
    return sorted(chosen)


def int_color_to_hex(color_int: int) -> str:
    return f"{int(color_int) & 0xFFFFFF:06X}"


def rect_area_intersection(a: fitz.Rect, b: fitz.Rect) -> float:
    inter = a & b
    if inter.is_empty or inter.width <= 0 or inter.height <= 0:
        return 0.0
    return float(inter.width * inter.height)


def extract_native_text_blocks(page: fitz.Page, scale_x: float, scale_y: float) -> tuple[list[dict], int]:
    data = page.get_text("dict")
    blocks_out: list[dict] = []
    char_count = 0
    for block in data.get("blocks", []):
        if block.get("type") != 0:
            continue
        lines_out: list[dict] = []
        for line in block.get("lines", []):
            spans_out: list[dict] = []
            for span in line.get("spans", []):
                raw = span.get("text", "")
                stripped = raw.strip()
                if not stripped:
                    continue
                char_count += len("".join(stripped.split()))
                flags = int(span.get("flags", 0))
                sbbox = span["bbox"]
                spans_out.append({
                    "text": raw,
                    "font": span.get("font", ""),
                    "sizePt": round(float(span.get("size", 12.0)), 2),
                    "color": int_color_to_hex(span.get("color", 0)),
                    "bold": bool(flags & 16),
                    "italic": bool(flags & 2),
                    "boxPt": [round(float(v), 2) for v in sbbox],
                    "boxPx": [
                        round(sbbox[0] * scale_x),
                        round(sbbox[1] * scale_y),
                        round(sbbox[2] * scale_x),
                        round(sbbox[3] * scale_y),
                    ],
                })
            if spans_out:
                lb = line["bbox"]
                lines_out.append({
                    "boxPt": [round(float(v), 2) for v in lb],
                    "boxPx": [
                        round(lb[0] * scale_x),
                        round(lb[1] * scale_y),
                        round(lb[2] * scale_x),
                        round(lb[3] * scale_y),
                    ],
                    "spans": spans_out,
                })
        if lines_out:
            bb = block["bbox"]
            blocks_out.append({
                "boxPt": [round(float(v), 2) for v in bb],
                "boxPx": [
                    round(bb[0] * scale_x),
                    round(bb[1] * scale_y),
                    round(bb[2] * scale_x),
                    round(bb[3] * scale_y),
                ],
                "lines": lines_out,
            })
    return blocks_out, char_count


def extract_xobject_rgba(doc: fitz.Document, xref: int, smask: int) -> Image.Image:
    px = fitz.Pixmap(doc, xref)
    if px.colorspace is None or px.colorspace.n != 3:
        px = fitz.Pixmap(fitz.csRGB, px)
    arr = np.frombuffer(px.samples, dtype=np.uint8).reshape(px.height, px.width, px.n)
    rgb = arr[:, :, :3].astype(np.float32)

    if smask:
        ms = fitz.Pixmap(doc, smask)
        if ms.n != 1:
            ms = fitz.Pixmap(fitz.csGRAY, ms)
        a = np.frombuffer(ms.samples, dtype=np.uint8).reshape(ms.height, ms.width)
        if (ms.width, ms.height) != (px.width, px.height):
            rgb_im = Image.fromarray(rgb.astype(np.uint8), mode="RGB").resize(
                (ms.width, ms.height), Image.Resampling.NEAREST
            )
            rgb = np.asarray(rgb_im, dtype=np.float32)
        if "/Matte" in doc.xref_object(smask):
            af = a.astype(np.float32) / 255.0
            safe = np.maximum(af[..., None], 1e-3)
            rgb = np.where(af[..., None] > 0.02, np.clip(rgb / safe, 0.0, 255.0), rgb)
        rgba = np.dstack([np.clip(np.rint(rgb), 0, 255).astype(np.uint8), a])
        return Image.fromarray(rgba, mode="RGBA")
    return Image.fromarray(rgb.astype(np.uint8), mode="RGB").convert("RGBA")


def preflight(pdf_path: Path, work_dir: Path, dpi: int, max_px: int, pages_spec: str | None) -> dict:
    if not pdf_path.is_file():
        raise FileNotFoundError(f"PDF not found: {pdf_path}")

    pages_dir = work_dir / "pages"
    extracted_dir = work_dir / "extracted"
    pages_dir.mkdir(parents=True, exist_ok=True)
    extracted_dir.mkdir(parents=True, exist_ok=True)

    doc = fitz.open(pdf_path)
    total_pages = len(doc)
    selected = parse_pages(pages_spec, total_pages)
    results: list[dict] = []

    for page_num in selected:
        page = doc[page_num - 1]
        rect = page.rect
        pt_w, pt_h = float(rect.width), float(rect.height)
        in_w, in_h = pt_w / 72.0, pt_h / 72.0

        desired_scale = dpi / 72.0
        if max(pt_w * desired_scale, pt_h * desired_scale) > max_px:
            desired_scale = max_px / max(pt_w, pt_h)

        pix = page.get_pixmap(matrix=fitz.Matrix(desired_scale, desired_scale), alpha=False)
        px_w, px_h = int(pix.width), int(pix.height)
        scale_x = px_w / pt_w
        scale_y = px_h / pt_h

        png_path = pages_dir / f"page-{page_num:02d}.png"
        img = Image.frombytes("RGB", (px_w, px_h), pix.samples)
        img.save(png_path, format="PNG", dpi=(round(scale_x * 72), round(scale_y * 72)))

        text_blocks, char_count = extract_native_text_blocks(page, scale_x, scale_y)
        drawings = page.get_drawings()
        drawing_count = len(drawings)
        filled_rects = sum(1 for d in drawings if d.get("fill") is not None and len(d.get("items", [])) <= 8)
        stroke_lines = sum(1 for d in drawings if d.get("fill") is None and d.get("color") is not None and len(d.get("items", [])) == 1)
        drawings_summary = {
            "total": drawing_count,
            "filledShapesApprox": filled_rects,
            "strokeLinesApprox": stroke_lines,
        }

        page_area = max(pt_w * pt_h, 1.0)
        img_infos = page.get_image_info(xrefs=True)
        smask_map = {int(item[0]): int(item[1]) for item in page.get_images(full=True)}
        max_img_cover = 0.0
        native_images: list[dict] = []
        for idx, info in enumerate(img_infos, 1):
            ibbox = fitz.Rect(info["bbox"])
            cover = rect_area_intersection(rect, ibbox) / page_area
            max_img_cover = max(max_img_cover, cover)
            xref = int(info.get("xref", 0))
            smask = int(info.get("smask") or smask_map.get(xref, 0))
            saved_img = None
            if xref > 0 and cover > 0.0005:
                try:
                    rgba_im = extract_xobject_rgba(doc, xref, smask)
                    out_img = extracted_dir / f"page-{page_num:02d}-img-{idx:02d}-xref{xref}.png"
                    rgba_im.save(out_img, format="PNG")
                    saved_img = str(out_img)
                except Exception:
                    saved_img = None
            native_images.append({
                "index": idx,
                "xref": xref,
                "coverage": round(cover, 4),
                "width": info.get("width"),
                "height": info.get("height"),
                "boxPt": [round(float(v), 2) for v in ibbox],
                "boxPx": [
                    round(ibbox.x0 * scale_x),
                    round(ibbox.y0 * scale_y),
                    round(ibbox.x1 * scale_x),
                    round(ibbox.y1 * scale_y),
                ],
                "extractedPath": saved_img,
            })

        if char_count < 20:
            mode = "flattened"
        elif max_img_cover >= 0.80 or drawing_count > 150:
            mode = "hybrid"
        else:
            mode = "native"

        results.append({
            "pageNumber": page_num,
            "ptWidth": round(pt_w, 2),
            "ptHeight": round(pt_h, 2),
            "inWidth": round(in_w, 4),
            "inHeight": round(in_h, 4),
            "pxWidth": px_w,
            "pxHeight": px_h,
            "pxPerPt": round((scale_x + scale_y) * 0.5, 4),
            "mode": mode,
            "pngPath": str(png_path.resolve()),
            "textCharCount": char_count,
            "textBlockCount": len(text_blocks),
            "drawingCount": drawing_count,
            "nativeDrawingsSummary": drawings_summary,
            "imageCount": len(img_infos),
            "maxImageCoverage": round(max_img_cover, 4),
            "nativeTextBlocks": text_blocks,
            "nativeImages": native_images,
        })

    manifest = {
        "sourcePdf": str(pdf_path.resolve()),
        "sourceSha256": sha256_file(pdf_path),
        "totalPages": total_pages,
        "selectedPages": selected,
        "pages": results,
    }
    manifest_path = work_dir / "preflight.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    summary = {
        "preflight": str(manifest_path.resolve()),
        "totalPages": total_pages,
        "pages": [
            {
                "pageNumber": p["pageNumber"],
                "ptSize": [p["ptWidth"], p["ptHeight"]],
                "pxSize": [p["pxWidth"], p["pxHeight"]],
                "mode": p["mode"],
                "textCharCount": p["textCharCount"],
                "drawingCount": p["drawingCount"],
                "imageCount": p["imageCount"],
                "maxImageCoverage": p["maxImageCoverage"],
                "pngPath": p["pngPath"],
            }
            for p in results
        ],
    }
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path, help="Input PDF path")
    parser.add_argument("work_dir", type=Path, help="Output work directory")
    parser.add_argument("--dpi", type=int, default=216, help="Target render DPI (default: 216)")
    parser.add_argument("--max-px", type=int, default=4096, help="Maximum rendered edge in pixels")
    parser.add_argument("--pages", type=str, default=None, help="Page subset, e.g. '1-3,5'")
    args = parser.parse_args()
    summary = preflight(args.pdf.resolve(), args.work_dir.resolve(), args.dpi, args.max_px, args.pages)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
