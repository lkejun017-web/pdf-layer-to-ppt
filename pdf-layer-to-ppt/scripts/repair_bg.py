"""Deterministic background repair, mask-constrained compositing, and solid-backdrop alpha extraction."""

import argparse
import json
from pathlib import Path

import cv2
import numpy as np
from PIL import Image


def parse_box(spec: str) -> tuple[int, int, int, int]:
    parts = [int(round(float(v.strip()))) for v in spec.split(",")]
    if len(parts) != 4 or parts[0] >= parts[2] or parts[1] >= parts[3]:
        raise ValueError(f"Invalid box: {spec}")
    return tuple(parts)  # type: ignore[return-value]


def parse_hex_rgb(spec: str) -> np.ndarray:
    s = spec.strip().lstrip("#")
    if len(s) != 6:
        raise ValueError(f"Expected 6-char hex color: {spec}")
    return np.array([int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)], dtype=np.float32)


def repair_component_auto(
    rgb: np.ndarray,
    comp_mask: np.ndarray,
    all_mask: np.ndarray,
    method: str,
    valid_mask: np.ndarray | None = None,
) -> tuple[np.ndarray, str]:
    h, w = rgb.shape[:2]
    ys, xs = np.nonzero(comp_mask)
    if len(ys) == 0:
        return rgb, "empty"

    y1, y2 = max(0, int(ys.min()) - 14), min(h, int(ys.max()) + 15)
    x1, x2 = max(0, int(xs.min()) - 14), min(w, int(xs.max()) + 15)

    sub_rgb = rgb[y1:y2, x1:x2]
    sub_comp = comp_mask[y1:y2, x1:x2]
    sub_all = all_mask[y1:y2, x1:x2]

    if method == "hband":
        # Horizontal gradient band: reconstruct per-column RGB from median of unmasked pixels inside valid band
        out = sub_rgb.copy()
        valid_px = (sub_all == 0)
        if valid_mask is not None:
            valid_px &= (valid_mask[y1:y2, x1:x2] > 0)
        for col in range(sub_rgb.shape[1]):
            col_valid = valid_px[:, col]
            if np.any(col_valid):
                col_rgb = np.median(sub_rgb[col_valid, col, :], axis=0)
                mask_rows = sub_comp[:, col] > 0
                out[mask_rows, col, :] = np.clip(np.rint(col_rgb), 0, 255).astype(np.uint8)
        return out, "hband"

    if method == "vband":
        # Vertical gradient band: reconstruct per-row RGB from median of unmasked pixels inside valid band
        out = sub_rgb.copy()
        valid_px = (sub_all == 0)
        if valid_mask is not None:
            valid_px &= (valid_mask[y1:y2, x1:x2] > 0)
        for row in range(sub_rgb.shape[0]):
            row_valid = valid_px[row, :]
            if np.any(row_valid):
                row_rgb = np.median(sub_rgb[row, row_valid, :], axis=0)
                mask_cols = sub_comp[row, :] > 0
                out[row, mask_cols, :] = np.clip(np.rint(row_rgb), 0, 255).astype(np.uint8)
        return out, "vband"

    kernel_ring = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15))
    dilated = cv2.dilate(sub_comp, kernel_ring, iterations=1)
    ring = (dilated > 0) & (sub_all == 0)
    if valid_mask is not None:
        ring &= valid_mask[y1:y2, x1:x2] > 0

    if np.count_nonzero(ring) < 12:
        chosen = "telea" if method in ("auto", "telea") else method
        if chosen == "ns":
            repaired = cv2.inpaint(cv2.cvtColor(sub_rgb, cv2.COLOR_RGB2BGR), sub_comp, 5, cv2.INPAINT_NS)
            return cv2.cvtColor(repaired, cv2.COLOR_BGR2RGB), "ns"
        repaired = cv2.inpaint(cv2.cvtColor(sub_rgb, cv2.COLOR_RGB2BGR), sub_comp, 5, cv2.INPAINT_TELEA)
        return cv2.cvtColor(repaired, cv2.COLOR_BGR2RGB), "telea"

    ring_pixels = sub_rgb[ring].astype(np.float32)
    std_max = float(np.max(np.std(ring_pixels, axis=0)))

    if method == "solid" or (method == "auto" and std_max <= 3.5):
        median_rgb = np.median(ring_pixels, axis=0)
        out = sub_rgb.copy()
        out[sub_comp > 0] = np.clip(np.rint(median_rgb), 0, 255).astype(np.uint8)
        return out, "solid"

    if method == "gradient" or method == "auto":
        ry, rx = np.nonzero(ring)
        A = np.column_stack([rx.astype(np.float64), ry.astype(np.float64), np.ones(len(rx))])
        my, mx = np.nonzero(sub_comp)
        M = np.column_stack([mx.astype(np.float64), my.astype(np.float64), np.ones(len(mx))])
        pred_ring = np.zeros_like(ring_pixels, dtype=np.float64)
        pred_mask = np.zeros((len(my), 3), dtype=np.float64)
        for ch in range(3):
            coef, _, _, _ = np.linalg.lstsq(A, ring_pixels[:, ch].astype(np.float64), rcond=None)
            pred_ring[:, ch] = A @ coef
            pred_mask[:, ch] = M @ coef
        rmse = float(np.sqrt(np.mean((pred_ring - ring_pixels) ** 2)))
        if method == "gradient" or rmse <= 4.5:
            out = sub_rgb.copy()
            out[my, mx] = np.clip(np.rint(pred_mask), 0, 255).astype(np.uint8)
            return out, "gradient"

    flag = cv2.INPAINT_NS if method == "ns" else cv2.INPAINT_TELEA
    repaired = cv2.inpaint(cv2.cvtColor(sub_rgb, cv2.COLOR_RGB2BGR), sub_comp, 5, flag)
    return cv2.cvtColor(repaired, cv2.COLOR_BGR2RGB), ("ns" if method == "ns" else "telea")


def cmd_inpaint(args: argparse.Namespace) -> None:
    with Image.open(args.source) as src_im:
        src_rgba = src_im.convert("RGBA")
        src_rgb = np.asarray(src_rgba.convert("RGB"))
        src_alpha = np.asarray(src_rgba.getchannel("A"))
    with Image.open(args.mask) as m_im:
        if m_im.size != src_rgba.size:
            raise ValueError(f"Mask size {m_im.size} differs from source {src_rgba.size}")
        mask = (np.asarray(m_im.convert("L")) > 0).astype(np.uint8) * 255

    h, w = src_rgb.shape[:2]
    out_rgb = src_rgb.copy()
    used_methods: list[str] = []

    if args.region:
        work_mask = np.zeros_like(mask)
        for reg in args.region:
            x1, y1, x2, y2 = parse_box(reg)
            x1, y1 = max(0, x1), max(0, y1)
            x2, y2 = min(w, x2), min(h, y2)
            sub_mask = np.zeros_like(mask)
            sub_mask[y1:y2, x1:x2] = mask[y1:y2, x1:x2]
            reg_valid = np.zeros_like(mask)
            reg_valid[y1:y2, x1:x2] = 255
            if np.any(sub_mask):
                patch, used = repair_component_auto(out_rgb, sub_mask, mask, args.method, valid_mask=reg_valid)
                ys, xs = np.nonzero(sub_mask)
                py1, py2 = max(0, int(ys.min()) - 14), min(h, int(ys.max()) + 15)
                px1, px2 = max(0, int(xs.min()) - 14), min(w, int(xs.max()) + 15)
                local_mask = sub_mask[py1:py2, px1:px2] > 0
                out_rgb[py1:py2, px1:px2][local_mask] = patch[local_mask]
                used_methods.append(used)
            work_mask |= sub_mask
        remain = mask & (~work_mask)
    else:
        remain = mask

    if np.any(remain):
        num_labels, labels = cv2.connectedComponents((remain > 0).astype(np.uint8), connectivity=8)
        for lbl in range(1, num_labels):
            comp = ((labels == lbl).astype(np.uint8)) * 255
            patch, used = repair_component_auto(out_rgb, comp, mask, args.method)
            ys, xs = np.nonzero(comp)
            py1, py2 = max(0, int(ys.min()) - 14), min(h, int(ys.max()) + 15)
            px1, px2 = max(0, int(xs.min()) - 14), min(w, int(xs.max()) + 15)
            local_mask = comp[py1:py2, px1:px2] > 0
            out_rgb[py1:py2, px1:px2][local_mask] = patch[local_mask]
            used_methods.append(used)

    # Strictly preserve unmasked pixels
    final_rgb = np.where(mask[..., None] > 0, out_rgb, src_rgb)
    out_rgba = np.dstack([final_rgb, src_alpha])
    args.output.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(out_rgba, mode="RGBA").save(args.output)
    print(json.dumps({
        "output": str(args.output),
        "components": len(used_methods),
        "methods": sorted(set(used_methods)),
    }))


def cmd_crop_for_edit(args: argparse.Namespace) -> None:
    with Image.open(args.source) as src_im:
        src = src_im.convert("RGB")
    with Image.open(args.mask) as m_im:
        if m_im.size != src.size:
            raise ValueError("Mask size differs from source")
        mask = m_im.convert("L")

    w, h = src.size
    if args.box:
        x1, y1, x2, y2 = parse_box(args.box)
    else:
        bbox = mask.getbbox()
        if bbox is None:
            raise ValueError("Empty mask and no --box specified")
        x1, y1, x2, y2 = bbox

    cx1 = max(0, x1 - args.pad)
    cy1 = max(0, y1 - args.pad)
    cx2 = min(w, x2 + args.pad)
    cy2 = min(h, y2 + args.pad)

    crop = src.crop((cx1, cy1, cx2, cy2))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    crop.save(args.output)

    meta_path = args.output.with_suffix(".meta.json")
    meta = {
        "source": str(args.source.resolve()),
        "sourceSize": [w, h],
        "cropBox": [cx1, cy1, cx2, cy2],
        "cropSize": [cx2 - cx1, cy2 - cy1],
    }
    meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")

    if args.guide_out:
        crop_arr = np.asarray(crop).astype(np.float32)
        m_crop = (np.asarray(mask.crop((cx1, cy1, cx2, cy2))) > 0)[..., None]
        tint = np.array([255.0, 48.0, 140.0], dtype=np.float32)
        blended = np.where(m_crop, crop_arr * 0.55 + tint * 0.45, crop_arr)
        args.guide_out.parent.mkdir(parents=True, exist_ok=True)
        Image.fromarray(np.clip(np.rint(blended), 0, 255).astype(np.uint8), mode="RGB").save(args.guide_out)

    print(json.dumps({"crop": str(args.output), "meta": str(meta_path), "cropBox": [cx1, cy1, cx2, cy2]}))


def cmd_composite(args: argparse.Namespace) -> None:
    with Image.open(args.source) as src_im:
        src = src_im.convert("RGBA")
    with Image.open(args.mask) as m_im:
        if m_im.size != src.size:
            raise ValueError("Mask size differs from source")
        mask = m_im.convert("L")
    with Image.open(args.candidate) as cand_im:
        cand = cand_im.convert("RGBA")

    box: tuple[int, int, int, int] | None = None
    if args.meta:
        meta = json.loads(Path(args.meta).read_text(encoding="utf-8"))
        box = tuple(meta["cropBox"])  # type: ignore[assignment]
    elif args.box:
        box = parse_box(args.box)

    if box is not None:
        x1, y1, x2, y2 = box
        target_size = (x2 - x1, y2 - y1)
        if cand.size != target_size:
            cand = cand.resize(target_size, Image.Resampling.LANCZOS)
        canvas = src.copy()
        canvas.paste(cand, (x1, y1))
    else:
        if cand.size != src.size:
            cand = cand.resize(src.size, Image.Resampling.LANCZOS)
        canvas = cand

    result = Image.composite(canvas, src, mask)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    result.save(args.output)
    print(json.dumps({"output": str(args.output), "size": list(result.size)}))


def cmd_extract_alpha(args: argparse.Namespace) -> None:
    with Image.open(args.candidate) as im:
        rgba = im.convert("RGBA")

    arr = np.asarray(rgba).astype(np.float32)
    rgb = arr[:, :, :3]
    in_alpha = arr[:, :, 3]

    # If image already has significant transparency, preserve it unless forced
    has_existing_alpha = bool(np.any(in_alpha < 250)) and args.bg_color == "auto"
    if has_existing_alpha:
        out_rgba_arr = arr.astype(np.uint8)
    else:
        if args.bg_color == "auto":
            border = np.concatenate([rgb[0, :], rgb[-1, :], rgb[:, 0], rgb[:, -1]], axis=0)
            bg = np.median(border, axis=0)
        else:
            bg = parse_hex_rgb(args.bg_color)

        dist = np.linalg.norm(rgb - bg[None, None, :], axis=2)
        t0 = float(args.tolerance)
        t1 = float(args.tolerance + max(1.0, args.softness))
        alpha_f = np.clip((dist - t0) / (t1 - t0), 0.0, 1.0)

        # Gentle background spill decontamination near edges
        safe_a = np.maximum(alpha_f[..., None], 0.15)
        edge_band = (alpha_f > 0.0) & (alpha_f < 1.0)
        decontam = np.where(
            edge_band[..., None],
            np.clip((rgb - (1.0 - alpha_f[..., None]) * bg[None, None, :]) / safe_a, 0.0, 255.0),
            rgb,
        )
        final_a = np.minimum(np.rint(alpha_f * 255.0), in_alpha).astype(np.uint8)
        out_rgba_arr = np.dstack([np.clip(np.rint(decontam), 0, 255).astype(np.uint8), final_a])

    out_im = Image.fromarray(out_rgba_arr, mode="RGBA")
    if args.canvas_size:
        cw, ch = [int(v) for v in args.canvas_size.lower().split("x", 1)]
        canvas = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        if args.place_box:
            x1, y1, x2, y2 = parse_box(args.place_box)
            tw, th = x2 - x1, y2 - y1
            if out_im.size != (tw, th):
                out_im = out_im.resize((tw, th), Image.Resampling.LANCZOS)
            canvas.paste(out_im, (x1, y1))
        else:
            if out_im.size != (cw, ch):
                out_im = out_im.resize((cw, ch), Image.Resampling.LANCZOS)
            canvas = out_im
        out_im = canvas

    args.output.parent.mkdir(parents=True, exist_ok=True)
    out_im.save(args.output)
    print(json.dumps({"output": str(args.output), "size": list(out_im.size)}))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_inp = sub.add_parser("inpaint", help="Deterministic solid/gradient/band/Telea background repair inside mask")
    p_inp.add_argument("source", type=Path)
    p_inp.add_argument("mask", type=Path)
    p_inp.add_argument("output", type=Path)
    p_inp.add_argument("--method", choices=("auto", "solid", "gradient", "hband", "vband", "telea", "ns"), default="auto")
    p_inp.add_argument("--region", action="append", default=[], help="Optional x1,y1,x2,y2 card/region bounding box")
    p_inp.set_defaults(func=cmd_inpaint)

    p_crop = sub.add_parser("crop-for-edit", help="Crop masked region with context padding for image generation")
    p_crop.add_argument("source", type=Path)
    p_crop.add_argument("mask", type=Path)
    p_crop.add_argument("output", type=Path)
    p_crop.add_argument("--box", default=None, help="x1,y1,x2,y2 (defaults to mask bbox)")
    p_crop.add_argument("--pad", type=int, default=64)
    p_crop.add_argument("--guide-out", type=Path, default=None)
    p_crop.set_defaults(func=cmd_crop_for_edit)

    p_comp = sub.add_parser("composite", help="Composite candidate strictly inside mask back onto source")
    p_comp.add_argument("source", type=Path)
    p_comp.add_argument("candidate", type=Path)
    p_comp.add_argument("mask", type=Path)
    p_comp.add_argument("output", type=Path)
    p_comp.add_argument("--box", default=None, help="Optional x1,y1,x2,y2 if candidate is cropped")
    p_comp.add_argument("--meta", type=Path, default=None, help="Optional .meta.json from crop-for-edit")
    p_comp.set_defaults(func=cmd_composite)

    p_alpha = sub.add_parser("extract-alpha", help="Convert solid-backdrop image into clean RGBA PNG")
    p_alpha.add_argument("candidate", type=Path)
    p_alpha.add_argument("output", type=Path)
    p_alpha.add_argument("--canvas-size", default=None, help="Optional WxH full canvas output")
    p_alpha.add_argument("--place-box", default=None, help="Optional x1,y1,x2,y2 placement inside canvas")
    p_alpha.add_argument("--bg-color", default="auto", help="auto or 6-char hex RGB (e.g. FFFFFF)")
    p_alpha.add_argument("--tolerance", type=float, default=26.0)
    p_alpha.add_argument("--softness", type=float, default=14.0)
    p_alpha.set_defaults(func=cmd_extract_alpha)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
