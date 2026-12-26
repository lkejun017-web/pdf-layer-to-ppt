"""Mask generation & foreground segmentation helpers (GrabCut, geometry masks, union, SAM 2.1)."""

import argparse
import hashlib
import json
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageChops


def resolve_size(ref: str) -> tuple[int, int]:
    if "x" in ref and not Path(ref).exists():
        w_s, h_s = ref.lower().split("x", 1)
        return int(w_s), int(h_s)
    with Image.open(ref) as im:
        return im.size


def parse_box(spec: str) -> tuple[int, int, int, int]:
    parts = [int(round(float(v.strip()))) for v in spec.split(",")]
    if len(parts) != 4 or parts[0] >= parts[2] or parts[1] >= parts[3]:
        raise ValueError(f"Invalid box: {spec}")
    return tuple(parts)  # type: ignore[return-value]


def parse_points(spec: str | None) -> list[tuple[int, int]]:
    if not spec:
        return []
    pts = []
    for item in spec.split(";"):
        item = item.strip()
        if not item:
            continue
        x_s, y_s = item.split(",", 1)
        pts.append((int(round(float(x_s))), int(round(float(y_s)))))
    return pts


def apply_morph(mask: np.ndarray, dilate: int, feather: int) -> np.ndarray:
    out = mask.copy()
    if dilate > 0:
        k = dilate * 2 + 1
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
        out = cv2.dilate(out, kernel, iterations=1)
    elif dilate < 0:
        k = (-dilate) * 2 + 1
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
        out = cv2.erode(out, kernel, iterations=1)
    if feather > 0:
        k = feather * 2 + 1
        out = cv2.GaussianBlur(out, (k, k), 0)
    return out


def cmd_rect_mask(args: argparse.Namespace) -> None:
    w, h = resolve_size(args.ref)
    mask = np.zeros((h, w), dtype=np.uint8)
    for b_spec in args.box:
        x1, y1, x2, y2 = parse_box(b_spec)
        x1, y1 = max(0, x1), max(0, y1)
        x2, y2 = min(w, x2), min(h, y2)
        if x1 >= x2 or y1 >= y2:
            continue
        r = max(0, int(round(args.radius)))
        if r == 0:
            cv2.rectangle(mask, (x1, y1), (x2 - 1, y2 - 1), 255, thickness=-1)
        else:
            r = min(r, (x2 - x1) // 2, (y2 - y1) // 2)
            cv2.rectangle(mask, (x1 + r, y1), (x2 - 1 - r, y2 - 1), 255, thickness=-1)
            cv2.rectangle(mask, (x1, y1 + r), (x2 - 1, y2 - 1 - r), 255, thickness=-1)
            for cx, cy in ((x1 + r, y1 + r), (x2 - 1 - r, y1 + r), (x1 + r, y2 - 1 - r), (x2 - 1 - r, y2 - 1 - r)):
                cv2.circle(mask, (cx, cy), r, 255, thickness=-1)
    mask = apply_morph(mask, args.dilate, args.feather)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(mask, mode="L").save(args.output)
    print(json.dumps({"mask": str(args.output), "size": [w, h], "nonzero": int(np.count_nonzero(mask))}))


def cmd_poly_mask(args: argparse.Namespace) -> None:
    w, h = resolve_size(args.ref)
    if args.rings_json:
        rings = json.loads(Path(args.rings_json).read_text(encoding="utf-8"))
    elif args.points:
        rings = [parse_points(args.points)]
    else:
        raise ValueError("Provide --rings-json or --points")

    mask = np.zeros((h, w), dtype=np.uint8)
    for idx, ring in enumerate(rings):
        pts = np.asarray(ring, dtype=np.int32).reshape((-1, 1, 2))
        val = 255 if idx == 0 else 0
        cv2.fillPoly(mask, [pts], val)
    mask = apply_morph(mask, args.dilate, args.feather)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(mask, mode="L").save(args.output)
    print(json.dumps({"mask": str(args.output), "size": [w, h], "nonzero": int(np.count_nonzero(mask))}))


def cmd_grabcut(args: argparse.Namespace) -> None:
    with Image.open(args.image) as im:
        rgb = np.asarray(im.convert("RGB"))
    h, w = rgb.shape[:2]
    bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)

    x1, y1, x2, y2 = parse_box(args.box)
    x1, y1 = max(0, x1), max(0, y1)
    x2, y2 = min(w, x2), min(h, y2)

    gc_mask = np.full((h, w), cv2.GC_BGD, dtype=np.uint8)
    gc_mask[y1:y2, x1:x2] = cv2.GC_PR_FGD

    fg_pts = parse_points(args.fg_points)
    bg_pts = parse_points(args.bg_points)
    for px, py in fg_pts:
        if 0 <= px < w and 0 <= py < h:
            cv2.circle(gc_mask, (px, py), max(2, args.seed_radius), int(cv2.GC_FGD), -1)
    for px, py in bg_pts:
        if 0 <= px < w and 0 <= py < h:
            cv2.circle(gc_mask, (px, py), max(2, args.seed_radius), int(cv2.GC_BGD), -1)

    bg_model = np.zeros((1, 65), np.float64)
    fg_model = np.zeros((1, 65), np.float64)
    init_mode = cv2.GC_INIT_WITH_MASK if (fg_pts or bg_pts) else cv2.GC_INIT_WITH_RECT
    rect = (x1, y1, max(1, x2 - x1), max(1, y2 - y1))
    cv2.grabCut(bgr, gc_mask, rect, bg_model, fg_model, args.iters, init_mode)

    bin_mask = np.where((gc_mask == cv2.GC_FGD) | (gc_mask == cv2.GC_PR_FGD), 255, 0).astype(np.uint8)
    bin_mask = apply_morph(bin_mask, args.dilate, args.feather)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(bin_mask, mode="L").save(args.output)
    print(json.dumps({"mask": str(args.output), "size": [w, h], "nonzero": int(np.count_nonzero(bin_mask))}))


def cmd_union_mask(args: argparse.Namespace) -> None:
    acc: Image.Image | None = None
    for p in args.masks:
        with Image.open(p) as im:
            gray = im.convert("L")
            if acc is None:
                acc = gray
            else:
                if gray.size != acc.size:
                    raise ValueError(f"Mask size mismatch: {p} is {gray.size}, expected {acc.size}")
                acc = ImageChops.lighter(acc, gray)
    if acc is None:
        raise ValueError("Provide at least one input mask")
    arr = np.asarray(acc, dtype=np.uint8)
    arr = apply_morph(arr, args.dilate, args.feather)
    if args.invert:
        arr = 255 - arr
    args.output.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(arr, mode="L").save(args.output)
    print(json.dumps({"mask": str(args.output), "size": list(acc.size), "nonzero": int(np.count_nonzero(arr))}))


def cmd_sam2(args: argparse.Namespace) -> None:
    import torch
    from pymatting import estimate_alpha_cf
    from sam2.build_sam import build_sam2
    from sam2.sam2_image_predictor import SAM2ImagePredictor
    from scipy.ndimage import binary_dilation, binary_erosion

    scene_data = json.loads(args.scene.read_text(encoding="utf-8"))
    slides = scene_data.get("slides", [scene_data])
    slide = next((s for s in slides if s.get("index", 1) == args.slide), None)
    if slide is None:
        raise ValueError(f"Slide index {args.slide} not found in {args.scene}")

    selected = [
        entry for entry in slide["entries"]
        if entry["type"] == "object" and "sam" in entry and (not args.only or entry["id"] in args.only)
    ]
    if not selected:
        raise ValueError("No matching object entries with 'sam' prompts found")

    source_path = (args.scene.parent / slide["source"]).resolve()
    with Image.open(source_path) as image:
        width, height = image.size
        rgba = np.asarray(image.convert("RGBA"))
        rgb = rgba[:, :, :3].copy()

    model = build_sam2(
        "configs/sam2.1/sam2.1_hiera_t.yaml",
        str(args.checkpoint),
        device=args.device,
        apply_postprocessing=False,
    )
    predictor = SAM2ImagePredictor(model)
    args.report_dir.mkdir(parents=True, exist_ok=True)
    results = []

    with torch.inference_mode():
        predictor.set_image(rgb)
        for i, entry in enumerate(selected, 1):
            prompt = entry["sam"]
            points = np.asarray(prompt["points"], dtype=float)
            labels = np.asarray(prompt["labels"])
            box = np.asarray(prompt["box"], dtype=float) if "box" in prompt else None
            masks, scores, _ = predictor.predict(
                point_coords=points, point_labels=labels, box=box, multimask_output=True
            )
            x, y = points.astype(int).T
            supported = [idx for idx, m in enumerate(masks) if np.array_equal(m[y, x] > 0, labels == 1)]
            if not supported:
                raise ValueError(f"All candidates miss required anchors: {entry['id']}")
            best = max(supported, key=lambda idx: scores[idx])
            mask = masks[best] > 0
            if args.matting_radius > 0:
                sure_fg = binary_erosion(mask, iterations=args.matting_radius)
                sure_bg = ~binary_dilation(mask, iterations=args.matting_radius)
                if not sure_fg.any() or not sure_bg.any():
                    raise ValueError(f"Matting trimap empty for {entry['id']}; reduce --matting-radius")
                trimap = np.full(mask.shape, 0.5)
                trimap[sure_fg] = 1.0
                trimap[sure_bg] = 0.0
                alpha = estimate_alpha_cf(rgb.astype(float) / 255.0, trimap)
            else:
                alpha = mask
            alpha_u8 = np.minimum(np.rint(np.clip(alpha, 0, 1) * 255), rgba[:, :, 3]).astype("uint8")
            dest = args.report_dir / f"{entry['id']}-mask-{i}.png"
            Image.fromarray(alpha_u8, mode="L").save(dest)
            results.append({
                "id": entry["id"],
                "mask": str(dest),
                "sha256": hashlib.sha256(dest.read_bytes()).hexdigest(),
                "score": float(scores[best]),
            })

    report_path = args.report_dir / "report.json"
    report_path.write_text(json.dumps({"slide": args.slide, "results": results}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"report": str(report_path), "count": len(results)}, ensure_ascii=False))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_rect = sub.add_parser("rect-mask", help="Create mask from one or more rectangles")
    p_rect.add_argument("ref", help="Reference image path or WxH")
    p_rect.add_argument("output", type=Path)
    p_rect.add_argument("--box", action="append", required=True, help="x1,y1,x2,y2 (repeatable)")
    p_rect.add_argument("--radius", type=int, default=0)
    p_rect.add_argument("--dilate", type=int, default=0)
    p_rect.add_argument("--feather", type=int, default=0)
    p_rect.set_defaults(func=cmd_rect_mask)

    p_poly = sub.add_parser("poly-mask", help="Create mask from polygon rings")
    p_poly.add_argument("ref", help="Reference image path or WxH")
    p_poly.add_argument("output", type=Path)
    p_poly.add_argument("--rings-json", type=str, default=None)
    p_poly.add_argument("--points", type=str, default=None, help="x1,y1;x2,y2;...")
    p_poly.add_argument("--dilate", type=int, default=0)
    p_poly.add_argument("--feather", type=int, default=0)
    p_poly.set_defaults(func=cmd_poly_mask)

    p_gc = sub.add_parser("grabcut", help="Extract object mask via OpenCV GrabCut")
    p_gc.add_argument("image", type=Path)
    p_gc.add_argument("output", type=Path)
    p_gc.add_argument("--box", required=True, help="x1,y1,x2,y2")
    p_gc.add_argument("--fg-points", default=None, help="x1,y1;x2,y2")
    p_gc.add_argument("--bg-points", default=None, help="x1,y1;x2,y2")
    p_gc.add_argument("--seed-radius", type=int, default=4)
    p_gc.add_argument("--iters", type=int, default=6)
    p_gc.add_argument("--dilate", type=int, default=0)
    p_gc.add_argument("--feather", type=int, default=1)
    p_gc.set_defaults(func=cmd_grabcut)

    p_union = sub.add_parser("union-mask", help="Union multiple grayscale masks")
    p_union.add_argument("output", type=Path)
    p_union.add_argument("masks", nargs="+", type=Path)
    p_union.add_argument("--dilate", type=int, default=0)
    p_union.add_argument("--feather", type=int, default=0)
    p_union.add_argument("--invert", action="store_true")
    p_union.set_defaults(func=cmd_union_mask)

    p_sam = sub.add_parser("sam2", help="Run SAM 2.1 + PyMatting extraction on scene objects")
    p_sam.add_argument("scene", type=Path)
    p_sam.add_argument("checkpoint", type=Path)
    p_sam.add_argument("report_dir", type=Path)
    p_sam.add_argument("--slide", type=int, default=1)
    p_sam.add_argument("--device", choices=("cpu", "mps", "cuda"), default="cpu")
    p_sam.add_argument("--matting-radius", type=int, default=0)
    p_sam.add_argument("--only", action="append", default=[])
    p_sam.set_defaults(func=cmd_sam2)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
