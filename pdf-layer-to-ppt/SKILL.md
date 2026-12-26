---
name: pdf-layer-to-ppt
description: >-
  将 PDF（尤其是扫描件、AI 生成整图页、设计稿扁平导出或混合排版 PDF）分层重建为可编辑 PowerPoint（.pptx）。
  继承图像拆层与遮挡补全原理：先对每页做 PDF 原生/扁平分诊，再分离原生矢量形状、表格、段落级可编辑文本框、位图前景主体与干净背景；
  对被遮挡的主体和复杂背景调用图像生成/补全模型并做严格 Mask 局部回贴，最后使用 python-pptx 组装并执行结构回读与视觉对照验证。
---

# PDF 分层重建可编辑 PPT（pdf-layer-to-ppt）

将整页位图化、扫描版、AI 生成或图文混排的 PDF 重建为**主体可移动、文字可按段编辑、形状可改色、遮挡有补全、背景干净无补丁**的 `.pptx` 演示文稿。

> 设计渊源与核心原则：本技能沿用 [photoshop-layer-split](https://github.com/lkejun017-web/photoshop-layer-split) 的“冻结结构 → 提取可见像素 → 仅对有证据遮挡区做生成补全 → 局部 Mask 约束回贴 → 独立回读验证”流水线，并针对 PPT 的容器特性升级为 **PDF 分诊、矢量形状识别、段落级文本框聚类、确定性背景擦字优先与无 PS 组装验证**。

## 环境与目录约定

- 本技能脚本目录：`<skill_dir>/scripts/`，参考文档：`<skill_dir>/references/`。
- 优先使用技能内置 Python 3.11+ 环境（`<skill_dir>/.venv/bin/python`，或使用 `uv venv` + `pip install -r scripts/requirements.txt` 安装）。首次运行先诊断环境：
  ```sh
  "<skill_dir>/.venv/bin/python" "<skill_dir>/scripts/doctor.py" --mode basic
  ```
- 若需启用 SAM 2.1 分割，按 [完整重建流程](references/reconstruction.md) 额外安装 `scripts/requirements-sam.txt` 与 SAM2 权重并用 `--mode sam2` 检查。
- **工作与产出目录**：
  - 每轮任务创建独立临时工作目录，不覆盖原 PDF。
  - 最终交付 `.pptx` 保存到用户指定路径或已配置的默认项目产出目录。

## 核心工作流

### 0. PDF 预检与分诊（Preflight）

运行预检脚本检查总页数、页面物理尺寸（pt / inch）、原生文本流、矢量图形与大图覆盖率，并导出高分辨率基准图 `pages/page-XX.png`：

```sh
"<skill_dir>/.venv/bin/python" "<skill_dir>/scripts/preflight.py" "<input.pdf>" "<work_dir>" --dpi 216
```

检查输出的 `<work_dir>/preflight.json` 并用 `read_file` 查看基准页图 `pages/page-XX.png`，按 `mode` 制定每页策略：

- **`flattened`（扁平/扫描/AI整图页）**：几乎无可用原生字符或整页被单张大图覆盖 → 执行完整 **1–5 步分层重建与补全流程**。
- **`hybrid`（混合页）**：同时存在原生文字与复合位图/文字压图区域 → 直接复用 `preflight.json` 中的精确原生文字坐标/字体/字号/颜色作为提示，并利用 `preflight.py` 自动解出的带 SMask Alpha 通道的无损 XObject 图像（可通过 `assetPath` 直通嵌入），仅对压字位图或复杂插画局部走抠图与补全。
- **`native`（纯原生排版页）**：原生文字与简单矢量齐全 → 直接提取 `nativeTextBlocks` 与原生嵌入图 `nativeImages` 组装，避免不必要栅格化与生图重绘。

### 1. 冻结结构、对象分类与遮挡关系

按 [schema 规范](references/schema.md) 为待处理页编写 `deck_scene.json`，先看画面再冻结结构，再动手抠图或生图：

1. **区分元素类型（勿把所有非文字都当位图抠！）**：
   - `text_block`：**段落级可编辑文本框**。按阅读块/卡片/列表聚类（不要把一段话拆成十几个零散单行框），记录 `boxPx`、对齐、行距、项目符号及各段 `runs`（文字、字体、字号 `sizePt`、颜色 `color`、加粗/斜体）。若 `preflight.json` 已有原生文本块，直接校准复用其精确字符串与字号。
   - `shape`：**PPT 原生矢量形状**。纯色/渐变卡片、圆角矩形、分割线、箭头、徽章边框等，优先建为原生形状（`rect`、`round_rect`、`oval`、`line`、`right_arrow` 等），确保用户在 PPT 里可直接改颜色、拉大小不变形。
   - `table`：**PPT 原生表格**。网格类数据表直接转为原生可编辑表格。
   - `object`：**位图前景主体**。照片、人物、商品、3D 渲染、复杂手绘插画、复杂图标，提取为带 Alpha 通道的透明 PNG。
2. **登记层叠与遮挡**：
   - 用 `backToFront` 明确每页从后到前的精确叠放顺序。
   - 仅当某个前景（文字、卡片或其他主体）**确实盖住**下层可独立移动的 `object` 时，才在 `occludes` 中登记 `{"front": "...", "behind": "..."}`。

### 2. 提取可见区域与生成 Mask

- **规则几何/圆角卡片/文字擦除区域**：用 `segment.py` 的 `rect-mask` / `poly-mask` 生成精确灰度 Mask；文字擦除区建议加适当外扩（`--dilate 4`～`6`），消除抗锯齿残边。
- **复杂位图主体 (`object`)**：
  - 已配置 SAM 2.1 时运行：
    ```sh
    "<skill_dir>/.venv/bin/python" "<skill_dir>/scripts/segment.py" sam2 "<deck_scene.json>" "<sam2_checkpoint.pt>" "<work_dir>/sam" --matting-radius 2
    ```
  - 无 SAM 2.1 时可用内置 GrabCut + 边缘细化：
    ```sh
    "<skill_dir>/.venv/bin/python" "<skill_dir>/scripts/segment.py" grabcut "<page.png>" "<mask.png>" --box x1,y1,x2,y2
    ```
- **合并背景修复遮罩**：用 `segment.py union-mask` 将本页所有前景（文字 + 卡片/形状 + 主体）Mask 合并为 `backgroundRepairMask`，确认没有漏掉旧字或投影残边。

### 3. 背景重建与遮挡主体补全

#### A. 重建干净背景（确定性优先，局部回贴保真）
1. **纯色、线性渐变与规则小区域**：优先用 `repair_bg.py inpaint` 确定性去字/去前景（`--method auto|solid|gradient|hband|vband|telea|ns`，可按卡片或渐变丝带区域分别 `--region` 修复；横向/纵向渐变丝带或箭头优先用 `hband` / `vband`），零幻觉、零色偏。
2. **复杂照片/插画背景被文字或前景遮挡**：
   - 先用 `repair_bg.py crop-for-edit` 裁出含上下文边距的局部区域，调用当前会话可用的图像编辑/生成工具（如 Antigravity 的 `image-generator` 子代理）移除指定文字/前景并补全背景。
   - 再用 `repair_bg.py composite` 将生成图严格约束在 `repairMask` 内合成回原图，**未遮挡区域 100% 保留原像素**。

#### B. 仅补全有遮挡证据的主体 (`occludes[].behind`)
- 无遮挡对象无需生成，由 `reconstruct_pptx.py` 直接从原图按 `visibleMask` 无损裁出透明 PNG（若为混合 PDF 提取出的干净原生 XObject 图层，可直接通过 `assetPath` 或 `completion` 传入）。
- 被遮挡的 `object`：
  1. 裁取包含完整主体上下文的参考图，调用图像生成/编辑工具生成该主体的**完整形态**，要求严格保持原图的视角、光照、材质与姿态，建议要求输出纯白/纯绿/透明底以便抠取。
  2. 若返回图带纯色背景而非真透明通道，用 `repair_bg.py extract-alpha` 转为全画幅 RGBA PNG 并对齐回原画布尺寸。
  3. 用 `read_file` 对照 `visibleMask` 检查补全区形状、位置与色调是否一致；每项补全均须在 `completion` 中登记 `path`、`taskId` 与 `provenance`。

### 4. 组装 `.pptx` 与结构校验

依次执行准备、构建与独立回读验证（详见 [完整重建流程](references/reconstruction.md)）：

```sh
"<skill_dir>/.venv/bin/python" "<skill_dir>/scripts/reconstruct_pptx.py" prepare "<deck_scene.json>" "<work_dir>/assets" "<work_dir>/design.json"
"<skill_dir>/.venv/bin/python" "<skill_dir>/scripts/reconstruct_pptx.py" build "<work_dir>/design.json" "<output.pptx>"
"<skill_dir>/.venv/bin/python" "<skill_dir>/scripts/reconstruct_pptx.py" verify "<work_dir>/design.json" "<output.pptx>"
```

`prepare` 与 `verify` 会强制校验：
- 所有被遮挡对象补全图的**可见区覆盖率 `>= 90%`** 且在遮挡区确实补出了像素（防止模型重绘漂移或漏补）；
- `repairMask` 完全覆盖所有前景可见区域；
- 最终 `.pptx` 的幻灯片尺寸、元素数量、叠放顺序、图像像素哈希与文本框原文完整无误。

### 5. 视觉渲染对照与交付

1. 运行预览渲染与像素对照脚本（优先 PowerPoint / LibreOffice 导出真实渲染图；无桌面导出器时自动回退合成预览，确保每页可对比）：
   ```sh
   "<skill_dir>/.venv/bin/python" "<skill_dir>/scripts/render_preview.py" "<output.pptx>" "<work_dir>/pages" "<work_dir>/preview"
   ```
2. 用 `read_file` 检查生成的对比图 `compare-XX.png`（原页 vs 重建 PPTX 渲染 vs 差异热力图），确认无旧字残影、无白边黑边、无文本溢出或明显错位。若发现局部问题，修复对应 Mask/文本框尺寸/补全图后重跑第 4–5 步。
3. 交付最终 `.pptx` 文件路径（使用 `file://` 可点击链接），向用户明确说明：
   - 每页采用的模式（`native` / `hybrid` / `flattened`）；
   - 哪些对象或局部背景使用了生成补全（`provenance`）；
   - 近似替换的字体（如无对应本地字体）及任何仍建议手工微调的细节。
