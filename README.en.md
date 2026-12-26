# PDF Layer-to-PPT · Agent Skill

[中文说明](README.md)

Reconstruct scanned, AI-generated, flattened-design, or hybrid PDFs into genuinely editable PowerPoint (`.pptx`) decks: foreground subjects become movable transparent layers, cards/arrows/dividers become native PowerPoint vector shapes, text is grouped into paragraph-level editable text boxes, occluded subjects are completed, and backgrounds are cleanly repaired and verified through independent readback.

> Adapted from the core engineering workflow of [lkejun017-web/photoshop-layer-split](https://github.com/lkejun017-web/photoshop-layer-split): **Freeze structure → Extract visible masks → Complete only evidence-backed occluded objects → Mask-constrained compositing → Independent readback verification**.

## Demo

![Flattened PDF page vs reconstructed editable PPTX with shifted foreground card](demo/layer-split-demo.png)

Left: a flattened synthetic PDF slide. Right: after layer reconstruction and moving the white card down-left—the occluded orange circle underneath is complete, the gradient background is cleanly restored, and the card and pointer line are native shapes.

## Page Triage Strategy

| Page Mode | Detection Signal | Pipeline Strategy |
| --- | --- | --- |
| **`flattened`** | Near-zero extractable text or full-page raster cover | Full layer split, deterministic/generative text removal, occlusion completion, and native vector/text rebuild |
| **`hybrid`** | Native text streams alongside complex bitmaps or rasterized glyphs | Reuse exact native text coordinates/sizes/colors, extract SMask RGBA PDF XObjects losslessly (`assetPath`), repair only masked overlays |
| **`native`** | Clean native text and simple vectors | Map directly to paragraph-level text boxes and embedded assets without lossy rasterization |

## Key Engineering Features

- **Lossless PDF SMask & Matte Extraction**: `preflight.py` pairs image XObjects with their PDF `/SMask` and un-premultiplies `/Matte` edges to recover crisp RGBA maps, callouts, shadows, and photos directly from hybrid PDFs.
- **Deterministic Background Repair First**: `repair_bg.py` prioritizes zero-hallucination deterministic reconstruction for solid backgrounds, 2D linear gradients, and horizontal/vertical gradient bands (`hband` / `vband`), while delegating complex photo/illustration holes via cropped edits + `repairMask`-constrained `Image.composite`.
- **Native PPTX Containers**: Maps elements cleanly to `object` (RGBA PNG), `shape` (`rect`, `round_rect`, `oval`, `line`, arrows with optional inner paragraphs), `table`, and multi-paragraph `text_block`s.
- **Strict Verification**: `reconstruct_pptx.py` enforces `>= 90%` visible outline coverage and non-zero behind-occluder pixels for completed objects, builds `.pptx` with `python-pptx`, and independently reads back slide dimensions, layer order, image SHA-256 digests, and paragraph text.

## Setup

Copy `pdf-layer-to-ppt/` to your skill root (`~/.gemini/config/skills/pdf-layer-to-ppt/` for Antigravity or `~/.codex/skills/pdf-layer-to-ppt/` for Codex) and install Python 3.11+ dependencies:

```sh
uv venv pdf-layer-to-ppt/.venv --python 3.12
uv pip install --python pdf-layer-to-ppt/.venv/bin/python -r pdf-layer-to-ppt/scripts/requirements.txt
pdf-layer-to-ppt/.venv/bin/python pdf-layer-to-ppt/scripts/doctor.py --mode basic
```

For optional **SAM 2.1 + PyMatting** cutout support, install `scripts/requirements-sam.txt` and `sam-2`, then verify with `doctor.py --mode sam2 --checkpoint /path/to/sam2.1_hiera_tiny.pt`.

## Smoke Test

```sh
pdf-layer-to-ppt/.venv/bin/python tests/smoke_test.py
```
