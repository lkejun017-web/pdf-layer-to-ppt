# `deck_scene.json` 结构规范与坐标规则

本规范定义 `reconstruct_pptx.py` 消费的场景描述文件格式。所有相对路径均以 `deck_scene.json` 所在目录为基准，也支持绝对路径。

## 顶层字段

```json
{
  "slideSizePt": [960, 540],
  "slides": [
    {
      "index": 1,
      "source": "pages/page-01.png",
      "background": {
        "mode": "image",
        "path": "work/slide-01/background-rgba.png",
        "repairMask": "work/slide-01/repair-mask.png",
        "sourceCandidate": "work/slide-01/bg-candidate.png"
      },
      "backToFront": ["bg_card", "hero_img", "title_block"],
      "occludes": [
        {"front": "title_block", "behind": "hero_img"}
      ],
      "entries": []
    }
  ]
}
```

- `slideSizePt`：`[widthPt, heightPt]`（可选；省略时若单页提供 `slideSizePt` 则以单页为准，或取 `source` 按 `72/216` 推算，建议显式填入 `preflight.json` 返回的 `ptWidth`、`ptHeight`）。
- `slides`：有序幻灯片数组。

## 单页字段 (`slide`)

- `index`：整数页码（1 起算）。
- `source`：基准渲染 PNG（RGB 或 RGBA，方向已固定）。所有 `boxPx` 和 Mask 像素坐标均以该图分辨率为准。
- `slideSizePt`：可选，覆写该页物理尺寸（通常统一由顶层 `slideSizePt` 决定）。
- `background`：
  - `mode: "solid"`：`{"mode": "solid", "color": "FFFFFF"}`（设置原生幻灯片纯色背景，无需图片）。
  - `mode: "image"`：
    - 方式 1（已外部合成好干净背景）：`{"mode": "image", "path": "clean-bg.png"}`（可选加 `repairMask` 让 `prepare` 校验遮罩完整覆盖前景）。
    - 方式 2（提交候选图由 `prepare` 自动局部合成）：`{"mode": "image", "sourceCandidate": "candidate.png", "repairMask": "repair.png"}`；`prepare` 会强制校验 `repairMask` 覆盖全部 `entries` 的 `visibleMask`，并只替换 `repairMask` 覆盖区域。
- `backToFront`：从最底层到最顶层的元素 ID 列表（不可重复、不可遗漏）。
- `occludes`：`[{"front": "<id>", "behind": "<object_id>"}]`。只有当 `front` 在 `backToFront` 中严格位于 `behind` 之后，且 `behind` 的 `type` 为 `"object"` 时才有效。
- `entries`：元素定义数组，每个元素必须具备唯一的 `id`、合法 `type` 与非空 `name`。

## 四类元素 (`entries[]`)

### 1. 位图主体 (`type: "object"`)

用于照片、插画、复杂图标或无法用原生矢量表达的前景图案。

```json
{
  "id": "hero_img",
  "type": "object",
  "name": "主视觉插画",
  "visibleMask": "work/slide-01/hero-visible.png",
  "sam": {"box": [120, 80, 900, 860], "points": [[450, 420]], "labels": [1]},
  "completion": {
    "path": "work/slide-01/hero-complete-rgba.png",
    "taskId": "s1-hero-01",
    "provenance": "image-generator"
  }
}
```

- `visibleMask`：与 `source` 同尺寸的 8 位灰度 PNG（`"L"`）。（使用 `assetPath` 直通模式且未被遮挡时可省略。）
- `assetPath`：可选，用于混合 PDF 中由 `preflight.py` 直接提取出的无损独立 RGBA XObject 图层（如透明地图、阴影、纯图照片等），当对象不在 `occludes[].behind` 中时直接使用该全画幅 RGBA PNG，不从 `source` 截图裁取。
- `completion`：**仅当该对象作为 `behind` 出现在 `occludes` 中时必填；无遮挡对象不得提供 `completion`**（直接从 `source` 配合 `visibleMask` 无损裁取，或使用 `assetPath`）。
  - `path`：与 `source` 同尺寸、已对齐的完整透明 RGBA PNG。
  - `taskId`：唯一生成任务标识（不可跨对象复用）。
  - `provenance`：生成或提取来源标识（例如图像生成模型名称或 `"pdf-xobject-xref42"`）。

### 2. 原生矢量形状 (`type: "shape"`)

用于卡片底板、矩形框、分隔线、箭头、圆形徽章等。

```json
{
  "id": "bg_card",
  "type": "shape",
  "name": "内容卡片",
  "shapeType": "round_rect",
  "boxPx": [80, 220, 940, 1280],
  "fillColor": "FFFFFF",
  "fillOpacity": 100,
  "lineColor": "E2E8F0",
  "lineWidthPt": 1.0,
  "lineOpacity": 100,
  "cornerRadius": 0.05,
  "visibleMask": "work/slide-01/bg-card-mask.png"
}
```

- `shapeType` 支持：`rect`、`round_rect`、`oval`、`line`、`right_arrow`、`left_arrow`、`up_arrow`、`down_arrow`。
- `boxPx`：`[x1, y1, x2, y2]`（基于 `source` 像素坐标；对于 `line` 表示起点 `(x1, y1)` 到终点 `(x2, y2)`）。
- `fillColor`：6 位十六进制 RGB 或 `"none"`（无填充）。`fillOpacity`：0–100（可选，默认 100）。
- `lineColor`：6 位十六进制 RGB 或 `"none"`（无边框，默认 `"none"`）。`lineWidthPt`：边框磅值。
- `cornerRadius`：仅 `round_rect` 有效，圆角比例 `0.0`～`0.5`。
- `paragraphs`：可选，若形状内嵌居中文案/标签文字，可直接附带段落数组（格式同 `text_block`）。
- `visibleMask`：可选；若该形状位于被修复的背景图上方，建议提供以参与背景修复遮罩完整性校验。

### 3. 段落级可编辑文本框 (`type: "text_block"`)

按视觉段落/列表/标题块组织，支持同框多段与段内多样式。

```json
{
  "id": "title_block",
  "type": "text_block",
  "name": "主标题",
  "visibleMask": "work/slide-01/title-mask.png",
  "boxPx": [96, 72, 1800, 210],
  "valign": "top",
  "wordWrap": true,
  "marginPt": [0, 0, 0, 0],
  "paragraphs": [
    {
      "align": "left",
      "lineSpacing": 1.15,
      "spaceAfterPt": 4,
      "bullet": false,
      "runs": [
        {"text": "核心架构：", "font": "PingFang SC", "sizePt": 28, "color": "0F172A", "bold": true},
        {"text": "分层重建", "font": "PingFang SC", "sizePt": 28, "color": "2563EB", "bold": true}
      ]
    }
  ]
}
```

- `boxPx`：`[x1, y1, x2, y2]`，文本框精确包围盒（**高度和宽度务必留出适当余量**，避免换字体后文字提前换行或撑爆）。
- `valign`：`top` | `middle` | `bottom`（默认 `top`）。
- `marginPt`：`[leftPt, topPt, rightPt, bottomPt]`（默认 `[0, 0, 0, 0]` 以对齐像素坐标）。
- `paragraphs[]`：
  - `align`：`left` | `center` | `right` | `justify`。
  - `lineSpacing`：倍数行距（如 `1.15`）或省略。
  - `spaceAfterPt` / `spaceBeforePt`：段前/段后距（pt）。
  - `bullet`：`true` 时为当前段落启用项目符号（或若原文自带 `"• "` 可按需保留/转标准列表）。
  - `runs[]`：`text`（必填）、`font`、`sizePt`（基于物理幻灯片尺寸换算的真实 pt，而非像素高度！）、`color`（6 位十六进制）、`bold`、`italic`、`underline`。
- **简化写法**：单个单行短标题也可写 `{"id": "...", "type": "text_block", "name": "...", "boxPx": [...], "text": "...", "sizePt": 24, "color": "000000", "font": "PingFang SC", "align": "left"}`，脚本会自动规范化为单段单 run。

### 4. 原生表格 (`type: "table"`)

```json
{
  "id": "data_table",
  "type": "table",
  "name": "对比表格",
  "boxPx": [100, 300, 1800, 900],
  "colWidthsPx": [500, 600, 600],
  "rowHeightsPx": [120, 160, 160, 160],
  "cells": [
    [
      {"text": "维度", "bold": true, "fillColor": "1E293B", "color": "FFFFFF", "sizePt": 14, "align": "center"},
      {"text": "方案 A", "bold": true, "fillColor": "1E293B", "color": "FFFFFF", "sizePt": 14, "align": "center"},
      {"text": "方案 B", "bold": true, "fillColor": "1E293B", "color": "FFFFFF", "sizePt": 14, "align": "center"}
    ]
  ]
}
```

## 物理字号换算提醒

- 若 PDF 页面尺寸为 `W_pt × H_pt`（例如 16:9 常见 `960 × 540 pt` 或 `720 × 405 pt`），渲染图尺寸为 `W_px × H_px`（如 `2880 × 1620 px`），则换算比例为 `pxPerPt = W_px / W_pt`（例如 `3.0`）。
- 在像素图上量得某行汉字高度约为 `H_char_px` 时，其 PPT 物理字号约为：
  `sizePt ≈ H_char_px / pxPerPt`（通常比字符像素高度略大 5%～15%，具体结合 `cap height` 与中文字形饱满度微调；若 `preflight.json` 提取到了原生 `sizePt`，直接使用原生值即可）。
