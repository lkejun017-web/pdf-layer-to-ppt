# PDF 分层重建可编辑 PPT：详细流程与验收指南

本文档补充 `SKILL.md` 的各阶段实操细则、补全提示规范、环境配置以及异常排查方式。

## 一、环境准备与可选 SAM2 安装

### 基础环境（已自带或通过 uv 安装）

```sh
uv venv "<skill_dir>/.venv" --python 3.12
uv pip install --python "<skill_dir>/.venv/bin/python" -r "<skill_dir>/scripts/requirements.txt"
"<skill_dir>/.venv/bin/python" "<skill_dir>/scripts/doctor.py" --mode basic
```

依赖包括：`pymupdf`（PDF 解析与渲染）、`python-pptx`（PPTX 构建与回读）、`pillow`、`numpy`、`scipy`、`opencv-python-headless`。

### 可选 SAM 2.1 高精度抠图环境

仅在遇到毛发、复杂剪影、多物体交叠且 GrabCut 精度不足时才需安装：

```sh
uv pip install --python "<skill_dir>/.venv/bin/python" -r "<skill_dir>/scripts/requirements-sam.txt"
SAM2_BUILD_CUDA=0 uv pip install --python "<skill_dir>/.venv/bin/python" \
  "sam-2 @ git+https://github.com/facebookresearch/sam2.git@2b90b9f5ceec907a1c18123530e92e794ad901a4"
```

官方校验通过的检查点为 [sam2.1_hiera_tiny.pt](https://dl.fbaipublicfiles.com/segment_anything_2/092824/sam2.1_hiera_tiny.pt)（SHA-256: `7402e0d864fa82708a20fbd15bc84245c2f26dff0eb43a4b5b93452deb34be69`），Apple Silicon Mac 可传 `--device mps` 或 `--device cpu`。

---

## 二、逐页分诊与规划要点

运行 `preflight.py` 后，重点核对 `preflight.json` 中的每个页面：

1. **何时按 `native` 走快速提取**：
   - `textCharCount > 30`、`fullPageImageCover < 0.7`，且文字未覆盖在复杂插画上。
   - 可将 `nativeTextBlocks` 按纵向间距和对齐自动合并成段落型 `text_block`；把嵌入的局部图片 `nativeImages` 当作无遮挡 `object`（或直接用其精确 bbox 做 `rect-mask`），背景色可从页面边角均值提取为 `mode: "solid"`。
2. **何时按 `flattened` 走完整拆层 + 补全**：
   - `textCharCount == 0` 或 `fullPageImageCover >= 0.85`（典型特征：扫描件、NotebookLM / AI 生图 PDF、Photoshop/Illustrator 扁平导出 PDF）。
   - 必须通过视觉读取 `pages/page-XX.png` 完成以下动作：
     - 区分可转原生矢量的矩形卡片/线条/箭头（`shape`）与必须保留位图的照片/插画（`object`）；
     - 切分段落级 `text_block`，核对字号、字体族、行距与局部加粗/高亮色；
     - 明确所有 `occludes` 遮挡边。

---

## 三、背景去字与局部补全实操技巧

### 1. 优先用确定性算法处理纯色/渐变/卡片底色

对纯色底或渐变底上的文字，**千万不要**把整页丢给生图模型擦字。推荐流程：

1. 对每组文字用 `segment.py rect-mask`（或 `poly-mask`）生成擦字区域 Mask，设置 `--dilate 5` 覆盖抗锯齿边缘。
2. 若文字压在多块不同颜色的卡片上，按卡片区域分别调用 `repair_bg.py inpaint --region x1,y1,x2,y2 --method auto`：
   - `auto` 模式会分析遮罩外环边界像素方差：方差小自动用 `solid` 中值填充；平滑梯度自动用二维线性平面 `gradient` 拟合；纹理区域使用 `telea` 修复。
   - 若擦除区位于横向/纵向渐变色带或箭头内（甚至上方有细线穿过），传 `--method hband` 或 `--method vband`（搭配严格的 `--region` 边界），会按列/行采样色带内部未遮罩像素的中位数，彻底避免边界漏色。
   - 所有修复严格限定在 Mask 内，不会改坏卡片边缘线。

### 2. 复杂照片/插画区域调用 `image-generator` 补全

当文字或前置卡片盖住复杂摄影图、渐变光影插画时：

1. 用 `repair_bg.py crop-for-edit` 裁出含充足上下文的局部切片（附带可选红线提示图）：
   ```sh
   python scripts/repair_bg.py crop-for-edit page.png repair-mask.png crop.png --box x1,y1,x2,y2 --pad 64 --guide-out crop-guide.png
   ```
2. 调用 `image-generator` 子代理（`invoke_subagent`，`TypeName: "image-generator"`），传入 `crop.png`（及 `crop-guide.png` 说明需擦除的区域），明确指令：
   - **背景擦字/补全**：只移除高亮标记区域内的文字/前景，严格保留周围原有光影、构图与纹理，不要新增任何文字或元素。
   - **被遮挡主体补全 (`occludes[].behind`)**：保持原图可见部分的角度、比例、配色与质感，补全被遮挡的缺失部分，并以纯白（或指定纯色高对比）干净背景输出完整对象。
3. 将生成结果对齐回原坐标：
   - 背景图通过 `repair_bg.py composite` 按 `repairMask` 局部回贴回原图（未遮挡部分 100% 保留原像素）；
   - 被遮挡主体若带纯色底，用 `repair_bg.py extract-alpha` 去底转 RGBA，再贴回全画幅透明画布，用 `read_file` 核对原可见轮廓与新补全区是否自然衔接。

---

## 四、组装校验与常见质量问题修复

执行 `reconstruct_pptx.py` 三段命令后，再运行 `render_preview.py` 生成对照图：

1. **常见报错与排查**：
   - `Generated candidate misses the visible outline (< 90%)`：说明生成图对可见区域的还原偏移、缩放了或被过度裁剪，重新对齐尺度/bbox 后再合成全画幅 RGBA。
   - `Generated candidate has no pixels behind its occluders`：说明生成结果并没有真正填满被遮挡位置（比如只抠了可见部分），检查生成图是否完整再提交。
   - `Background repair mask must cover all visible foreground`：检查是否有某个前景元素漏合并进 `backgroundRepairMask`，用 `segment.py union-mask` 补齐。
2. **常见视觉对照问题与微调**：
   - **文本框自动换行导致多出一行**：适度加宽 `boxPx` 的 `x2`（通常向右预留 4%～8% 缓冲，因不同系统字体宽度略异）或微调 `sizePt`（减 0.5～1 pt）。
   - **旧字残影/晕影**：将对应文字的 `visibleMask` 膨胀半径从 4 调大到 6～8，重跑 `repair_bg.py inpaint` 或局部补全。
   - **矢量卡片颜色与原图有轻微差异**：检查取色点是否取到了阴影或文字反光，应取卡片中心纯色区中位数 RGB。
   - **macOS 上无 LibreOffice 渲染**：`render_preview.py` 支持 `--engine auto|powerpoint|soffice|composite`；若本机未安装 LibreOffice 且暂不希望唤起 PowerPoint 窗口，可用 `--engine composite` 先做图层无损合成对齐核验，或使用 `--engine powerpoint` 调起本机 Microsoft PowerPoint 导出真实排版 PDF 并逐页转 PNG 对照。
