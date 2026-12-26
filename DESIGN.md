# Comaic 设计系统规范（DESIGN.md）

本文档锁定 Comaic 前端工作台的视觉体系、色彩 Token、后台任务语义、硬性红线、排版与断点，以及三层 CSS 架构。所有页面与组件修改均须以此为准。

## 1. 设计定位与原则

Comaic 是面向漫剧创作的长链路生产工具（大纲 → 分页脚本 → 画面设定 → 生图准备 → 漫画出图），交互模式为高密度**作业台（Operate）**：

- **内容优先，壳层退后**：使用冷中性清透蓝灰纸面呼应原版渐变标（`logo.svg`），让脚本文字、参考原图和漫画候选图成为视觉重心。
- **克制层级**：使用清晰的 `1px` 结构边框与轻微纸面投影区分区域，拒绝大面积彩色雾化、玻璃拟态和高模糊蓝影。
- **状态可扫读**：后台长任务状态统一收敛为 5 态（`queued` / `running` / `succeeded` / `failed` / `suspended`），通过颜色 + 图标 + 文案三通道同时表达。

## 2. 色彩 Token 体系

所有颜色集中声明在 [`frontend/src/assets/styles/tokens.css`](frontend/src/assets/styles/tokens.css)，作为全站唯一 CSS 变量源。禁止保留历史别名（如 `--color-*`、`--text-main`、`--panel-shadow`、`--panel-border`）。

### 2.1 画布、纸面与导航轨

| Token | 色值 | 用途 |
| --- | --- | --- |
| `--c-canvas` | `#F7F9FC` | 页面主画布底色 |
| `--c-surface` | `#FFFFFF` | 纸面卡片、顶栏、抽屉、对话框底色 |
| `--c-surface-subtle` | `#F1F5FA` | 轻底区块、表头、中性计数胶囊、页码签底色 |
| `--c-surface-hover` | `#E8EEF7` | 表格行悬停、进度条轨道底色 |
| `--c-rail-bg` | `#EEF2F8` | 左侧浅冰灰蓝导航轨底色 |
| `--c-rail-border` | `#DCE3EE` | 左侧导航轨分隔线与激活项边框 |
| `--c-border` | `#E2E8F0` | 通用 `1px` 结构边框 |
| `--c-border-strong` | `#CBD5E1` | 强调边框、输入框悬停边、页码签边框 |

### 2.2 文字层级与品牌色

| Token | 色值 | 用途 |
| --- | --- | --- |
| `--c-ink-primary` | `#0F172A` | 主标题、正文、重点数据 |
| `--c-ink-secondary` | `#475569` | 次要正文、表单标签、非激活导航文字 |
| `--c-ink-muted` | `#526075` | 辅助说明、时间戳、弱化元信息（在 `#F1F5FA` 轻底上对比度 5.83:1） |
| `--c-ink-placeholder` | `#64748B` | 输入框占位提示文字（在 `#FFFFFF` 纸面上对比度 4.76:1） |
| `--c-ink-inverse` | `#FFFFFF` | 深色底与主按钮上的反白文字 |
| `--c-accent` | `#1565F0` | 常规主按钮底色、焦点轮廓、运行态脉动圆点（与 `#FFFFFF` 对比度 5.06:1） |
| `--c-accent-text` | `#145CE0` | 浅底品牌文字、链接、左侧激活导航文字 |
| `--c-accent-hover` | `#1258D6` | 主按钮悬停底色 |
| `--c-accent-soft` | `#EEF4FF` | 浅蓝高亮底色、选中背景 |
| `--c-accent-border` | `#BFDBFE` | 浅蓝高亮边框 |
| `--c-brand-gradient` | `linear-gradient(135deg, #10B5F4 0%, #1565F0 52%, #7C3AED 100%)` | 品牌斜向渐变（严格限 3 处） |
| `--c-brand-gradient-h` | `linear-gradient(90deg, #10B5F4 0%, #1565F0 52%, #7C3AED 100%)` | 运行中进度条整轨横向渐变 |
| `--c-disabled-bg` | `#E2E8F0` | 禁用按钮纯灰底色（严禁使用渐变） |
| `--c-disabled-fg` | `#94A3B8` | 禁用按钮纯灰文字 |

### 2.3 选图与整本预览覆层（统一浅色纸面）

- `UnifiedQuickPicker.vue`（承接漫画 `ComicQuickPicker` 与参考图 `ReferenceQuickPicker`）与 `ComicStripPreviewModal.vue`（整本预览）统一采用与主工作台一致的浅色纸面配色（弹窗壳 `--c-surface`、图片浏览衬底 `--c-canvas`、图槽衬底 `--c-surface-subtle`、边框 `--c-border`），仅在图片局部快捷键角标保留半透明深色胶囊保证可读性，不再使用暗室背景 `--c-lightbox-bg`。

### 2.4 5 态后台 Job 语义（三通道：颜色 + 图标 + 文案）

| 状态 | 前景色 | 背景色 | 边框色 | 图标 | 中文 / 英文文案 |
| --- | --- | --- | --- | --- | --- |
| `queued` | `#475569` (`--c-job-queued-fg`) | `#F1F5F9` (`--c-job-queued-bg`) | `#CBD5E1` (`--c-job-queued-border`) | `Clock` | 排队中 / `Queued` |
| `running` | `#145CE0` (`--c-job-running-fg`) | `#EEF4FF` (`--c-job-running-bg`) | `#BFDBFE` (`--c-job-running-border`) | `8px` 蓝色脉动圆点（`prefers-reduced-motion` 下静态） | 运行中 / `Running` |
| `succeeded` | `#15803D` (`--c-job-succeeded-fg`) | `#ECFDF5` (`--c-job-succeeded-bg`) | `#A7F3D0` (`--c-job-succeeded-border`) | `CircleCheck` | 已完成 / `Completed` |
| `failed` | `#C81E1E` (`--c-job-failed-fg`) | `#FEF2F2` (`--c-job-failed-bg`) | `#FECACA` (`--c-job-failed-border`) | `CircleClose` | 失败 / `Failed` |
| `suspended` | `#B45309` (`--c-job-suspended-fg`) | `#FFFBEB` (`--c-job-suspended-bg`) | `#FDE68A` (`--c-job-suspended-border`) | `VideoPause` | 已暂停 / `Paused` |

## 3. 六条硬视觉红线

1. **清除彩雾与大蓝影**：
   - `body` 使用纯色 `--c-canvas`（`#F7F9FC`），删除径向蓝紫背景雾化与高模糊蓝影。
   - 纸面卡片统一使用 `1px solid var(--c-border)` + `0 1px 2px rgba(15, 23, 42, 0.04)`（`--shadow-sheet`）。
2. **渐变克制预算（仅限 3 处）**：
   - （a）原版品牌标 `frontend/src/assets/logo/logo.svg`；
   - （b）左侧激活导航项的 **3px 品牌渐变竖条** + 运行中 **3px 进度轨**；
   - （c）每页至多 **1 个核心 AI 生成主按钮**（发送、批量生成脚本/继续生成、批量生成参考图、准备每页提示词、生成漫画），且**不加发光投影**。
   - 常规保存/新增/确认按钮、`/settings` 二级导航、禁用按钮（纯灰 `#E2E8F0` / `#94A3B8`）与已完成进度条（纯绿 `#15803D`）**严禁使用渐变**。
3. **整轨定锚渐变进度条（`JobProgressBar`）**：
   - 运行中内层填充条固定 `width: 100%; height: 100%`，背景为整轨横向渐变 `linear-gradient(90deg, #10B5F4 0%, #1565F0 52%, #7C3AED 100%)`。
   - 通过 `clip-path: inset(0 calc(100% - var(--progress, 0%)) 0 0 round 9999px)` 随进度从左向右显露，严禁把三色渐变硬压缩进低进度短条。
   - 必须提供 `role="progressbar"`、`aria-valuemin="0"`、`aria-valuemax="100"` 与 `aria-valuenow`（确定进度时）；完成态（`succeeded`）切换为纯绿 `#15803D`。
4. **严禁系统 Emoji**：
   - 全部 UI 文案、徽标、按钮与 `frontend/src/i18n/messages.ts` 禁止出现任何系统 Emoji。
   - 图标统一采用 `@element-plus/icons-vue` 线性矢量 SVG：`14px` 用于行内/按钮，`16px` 用于导航/顶栏，通过 `currentColor` 继承文字色，装饰图标必须标注 `aria-hidden="true"`。
5. **禁用红色 `el-badge` 显示普通计数**：
   - 页签、规则、分段、任务分组等非错误数量统一使用中性灰胶囊（`.count-pill`）+ `tabular-nums`。
   - 计数为 `0` 时静默显示或隐藏；禁止手写 `transform` 偏移的 badge hack。
6. **排版、数字与 4 档断点**：
   - **标题与正文**：TopBar 承载页面唯一 `<h1>`（`18px / 600`），区块标题 `<h2>`（`15px / 600`），正文 `14px / 1.55`，大纲与脚本长文本限定 `max-width: 68ch`（`.prose-measure`）。
   - **等宽数字**：页码（`P01`）、计数、时间戳、耗时、概率统一使用 `font-variant-numeric: tabular-nums`（`.tabular`）。
   - **4 档断点**：
     - `wide`：`>= 1440px`
     - `desktop`：`1024px – 1439px`（其中 `1024px – 1279px` 左侧导航默认自动折叠至 `64px`）
     - `tablet`：`768px – 1023px`（左侧导航默认折叠至 `64px`）
     - `mobile`：`< 768px`（左侧导航收起为顶栏抽屉）

## 4. 样式三层架构

在 [`frontend/src/main.ts`](frontend/src/main.ts) 中严格按以下顺序引入，取代原 `global.css`：

1. [`frontend/src/assets/styles/tokens.css`](frontend/src/assets/styles/tokens.css)：全站唯一 CSS 变量源（色彩、阴影、圆角、布局尺寸、字体栈）。
2. [`frontend/src/assets/styles/element-overrides.css`](frontend/src/assets/styles/element-overrides.css)：将 `--c-*` 映射到 Element Plus `--el-*` 变量；统一 `.el-dialog` / `.el-drawer` 的 `100dvh`、`overscroll-behavior: contain` 与 `scroll-padding-top: 16px`；统一 `:focus-visible` 为 `2px solid var(--c-accent)`；约束 `.ai-gradient-button` 无发光投影且禁用态为纯灰。
3. [`frontend/src/assets/styles/surfaces.css`](frontend/src/assets/styles/surfaces.css)：定义基础排版重置、语义类（`.sheet`、`.workspace-bar`、`.folio-badge`、`.count-pill`、`.tabular`、`.prose-measure`、`.skip-link`）以及跨工作台共享的渐进式披露样式（`.workspace-quiet`、`.workspace-facts`、`.workspace-refs`、`.workspace-drafts`、`.editor-*`），全部基于 `tokens.css` 变量（不再维护独立的 `workspace.css` 覆盖表）；全局交互元素启用 `touch-action: manipulation`，并在 `prefers-reduced-motion: reduce` 下收敛动效。

## 5. 应用外壳与交互约定

- **无组件级 `<KeepAlive>`**：`AppShell.vue` 直接渲染 `<RouterView />`，不在内存中缓存工作台实例；后台任务进度由 `stores/jobs.ts` + `useJob` 恢复。
- **无障碍基线**：
  - `AppShell.vue` 顶部放置 `.skip-link` 直达 `#main-content`，并根据当前语言实时同步 `<html lang="zh-CN|en">`。
  - 所有交互控件保留可见 `:focus-visible` 焦点环；禁止按钮嵌套按钮或在 `<article role="button">` 内嵌套 `<el-button>`。
- **左侧导航轨（`SidebarNav.vue`）**：
  - 浅冰灰蓝底 `#EEF2F8`，宽 `208px`，可折叠至 `64px`（`768px – 1279.98px` 默认自动折叠），`< 768px` 收为顶栏抽屉。
  - 使用原生 `<RouterLink>` 呈现 `01–05` 工序与底部 `系统设置`，不放任何彩色状态圆点；激活项为纯白卡 `#FFFFFF` + `#145CE0` 文字 + 左侧 `3px` 品牌渐变竖条。
- **顶部栏（`TopBar.vue`）**：
  - 固定 `56px` 高度（移动端按需折行），内层容器与 `.app-shell__content` 统一对齐 `--workspace-max-width: 2160px`（兼顾 `1440×900` 与 4K 逻辑视口 `2560×1440`）：左侧为页面唯一 `<h1>` 与纯净项目下拉（管理增删改统一进入独立 `ProjectManagerDialog`）；右侧为后台任务聚合胶囊（打开 `JobActivityDrawer`，移除 5 秒轮询）与 `中 / EN` 切换。画风版本选择（`DrawingVersionSelector.vue`）下沉至 03/04/05 各工作台 `WorkspaceContextBar` 紧邻剧本下拉，不再占用全局顶栏。
- **项目与脚本上下文继承（`stores/projectContext.ts`）**：
  - 按 `projectId` 持久化记住最近操作的 `script_task_id`，并在项目删除或刷新列表后清理已删除项目残留，在 `/scripts`、`/visual-settings`、`/image-specs`、`/image-generation` 之间切换时自动携带。
