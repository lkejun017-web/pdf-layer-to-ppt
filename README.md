# PDF 分层重建可编辑 PPT · Agent Skill

[English](README.en.md)

把扫描版、AI 生成整图型、设计稿扁平导出或图文混排的 PDF，分层重建为真正可编辑的 PowerPoint（`.pptx`）：前景主体可独立移动、纯色/箭头/卡片转为原生 PPT 矢量形状、文字按段落聚类为可编辑文本框、被遮挡前景通过图像补全还原，并配备无 Photoshop 的独立结构回读与视觉对比校验。

> 本项目继承并拓展自 [lkejun017-web/photoshop-layer-split](https://github.com/lkejun017-web/photoshop-layer-split) 的核心工程思想：**结构冻结 → 可见区域提取 → 仅对有遮挡证据目标补全 → 局部 Mask 约束回贴 → 独立回读核验**。

## 原理演示

![原扁平 PDF 页面与分层重建并移动遮挡卡片后的演示对比](demo/layer-split-demo.png)

左侧为合成的扁平 PDF 页面。右侧为经 `pdf-layer-to-ppt` 分层重建后将白色前景卡片向左下方移动并编辑后的效果：原本被卡片挡住的橙色圆环已完整补全，背景渐变无缝修复，卡片与斜线均为原生矢量形状。

## 核心能力与页面分诊

| 页面类型 | 分诊特征 | 处理策略 |
| --- | --- | --- |
| **`flattened`（扁平/扫描/AI 整图）** | 无原生文本流或整页被单张位图覆盖 | 完整执行分层提取、确定性/生成式背景擦字、遮挡主体补全与矢量/段落重建 |
| **`hybrid`（混合排版）** | 既有原生文字流，又包含复合位图或特殊栅格字模 | 复用 PDF 原生字号/颜色坐标提示，自动解出带 SMask Alpha 的无损 XObject 图层（`assetPath`），局部修补压字区域 |
| **`native`（纯原生矢量）** | 原生文本与简单矢量齐全 | 直接映射段落级文本框与嵌入图像，避免不必要栅格化与重绘 |

## 工程亮点

- **SMask 无损解包与 Matte 反解**：`preflight.py` 自动匹配 PDF 中的 `/SMask` 与 `/Matte` 通道，无损提取自带透明通道的地图、图标、气泡与阴影，无需暴力抠图。
- **确定性背景去字优先**：`repair_bg.py` 针对 PPT 常见的纯色底、线性渐变、横向/纵向渐变色带（`hband` / `vband`）与卡片局部（`--region` 边界锁定）优先做确定性像素拟合；复杂照片或插画则切片交由图像编辑/生成模型，并用 `repairMask` 严格约束回贴区域，未遮挡像素 100% 保真。
- **原生容器适配**：区分 `object`（透明 PNG 主体）、`shape`（圆角矩形、箭头、直线与内置文字）、`table`（原生表格）与 `text_block`（段落级多样式文本框，支持局部高亮与项目符号）。
- **遮挡防漂移与独立回读**：`reconstruct_pptx.py` 强制校验遮挡补全图对原可见轮廓的覆盖率 `>= 90%` 且在遮挡区具备非零像素，生成 `.pptx` 后再次用 `python-pptx` 独立回读核验尺寸、图层序、字节哈希与文本内容。

## 安装与环境准备

### 安装 Skill

在 Codex / Antigravity 中可直接克隆本仓库，或把子目录 `pdf-layer-to-ppt/` 复制到你的全局技能目录：

- **Antigravity**：`~/.gemini/config/skills/pdf-layer-to-ppt/`
- **Codex**：`~/.codex/skills/pdf-layer-to-ppt/`（或使用 `skill-installer` 从 GitHub 仓库 `lkejun017-web/pdf-layer-to-ppt` 安装子目录 `pdf-layer-to-ppt`）

### 安装 Python 运行依赖

需要 Python 3.11 或 3.12（建议使用 `uv` 创建技能内置虚拟环境）：

```sh
uv venv pdf-layer-to-ppt/.venv --python 3.12
uv pip install --python pdf-layer-to-ppt/.venv/bin/python -r pdf-layer-to-ppt/scripts/requirements.txt
pdf-layer-to-ppt/.venv/bin/python pdf-layer-to-ppt/scripts/doctor.py --mode basic
```

若处理毛发、复杂剪影且需要 **SAM 2.1 + PyMatting** 分割，再额外安装：

```sh
uv pip install --python pdf-layer-to-ppt/.venv/bin/python -r pdf-layer-to-ppt/scripts/requirements-sam.txt
SAM2_BUILD_CUDA=0 uv pip install --python pdf-layer-to-ppt/.venv/bin/python \
  "sam-2 @ git+https://github.com/facebookresearch/sam2.git@2b90b9f5ceec907a1c18123530e92e794ad901a4"
pdf-layer-to-ppt/.venv/bin/python pdf-layer-to-ppt/scripts/doctor.py --mode sam2 --checkpoint /path/to/sam2.1_hiera_tiny.pt
```

## 快速测试

运行自带的端到端冒烟测试（会自动生成包含扁平页与原生页的双页合成 PDF，并走完预检、分割、修复、PPTX 组装、独立回读与视觉预览全流程）：

```sh
pdf-layer-to-ppt/.venv/bin/python tests/smoke_test.py
```

## 目录结构

```text
pdf-layer-to-ppt/
├── README.md
├── README.en.md
├── demo/
│   └── layer-split-demo.png
├── pdf-layer-to-ppt/
│   ├── SKILL.md
│   ├── references/
│   │   ├── reconstruction.md
│   │   └── schema.md
│   └── scripts/
│       ├── doctor.py              # 环境与渲染器诊断
│       ├── preflight.py           # PDF 分诊、原生线索提取与 SMask RGBA 解包
│       ├── segment.py             # GrabCut / 几何遮罩 / 联合遮罩 / SAM 2.1 分割
│       ├── repair_bg.py           # 纯色/渐变/色带擦字、局部切片回贴与去背景转透明
│       ├── reconstruct_pptx.py    # 场景校验、遮挡覆盖检查、PPTX 组装与回读验证
│       ├── render_preview.py      # LibreOffice / PowerPoint / 合成预览与像素对比
│       ├── requirements.txt
│       └── requirements-sam.txt
└── tests/
    └── smoke_test.py
```

## 运行与局限说明

- 全流程不依赖桌面 Photoshop，可在 macOS / Linux / Windows 上运行。
- 复杂照片或插画被文字/前景大面积遮挡时的语义补全，取决于当前 Agent 会话所接入的图像编辑/生成模型能力；无模型接入时仍可使用内置确定性去字、原生提取与 GrabCut/SAM2 分割。
- 交付前如需实机渲染对比，`render_preview.py` 优先使用 LibreOffice（`soffice`），也支持 macOS PowerPoint AppleScript 或纯 Python 合成预览作为回退方案。
