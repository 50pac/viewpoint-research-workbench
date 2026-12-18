# Deep Check · 投研工作台

**课程版入口**　双击 [DeepCheck.html](DeepCheck.html) 打开离线案例。Windows 完整工作台使用 [Setup-DeepCheck.cmd](Setup-DeepCheck.cmd)。首次安装需要 Python 3.12 和网络。

[三分钟演示、操作指南、数据口径与测试记录](COURSE.md)　·　[课堂案例原始数据与出处](course/cases.json)

首页选择模型与思考程度，或直接进入历史记录。输入目标公司后先准备资料，再选择财报分析、研报分析或综合分析。资料可来自联网目录、手工上传或授权导入的 Wind 目录。原始财务计算继续由 Python 执行。

**目标公司 → 准备资料 → 选择模式与原件 → 开始分析 → 复核证据 → 导出报告**

搜索只获取候选。工作台在用户勾选并提交后才下载所选原文。不同模式可共用本次候选，保留各自的勾选和历史。离线文件只含美的集团和海尔智家的固定案例，允许切换选材、回看当时的预测，再揭晓后续年报。

## 主要功能

| 分析模式 | 可选主要资料 | 一次任务的结果 |
| --- | --- | --- |
| 财报分析 | 一至十四份财报 | 年报、季度及中期财报自动分组，按报告期排序；财报阅读、原格核对、财务指标与变化、现金及营运资金关系、附注事项、证据位置与未覆盖范围 |
| 研报分析 | 同公司一至六份研报 | 单篇解读；同机构前后两篇比较；多篇及跨机构共同认识、列示预测差异、方向分歧、不可比口径和独家观点 |
| 综合分析 | 一至十四份财报，以及同公司一至六份研报 | 财务事实与研报判断交叉核验，区分一致、冲突及依据不足，并说明经营含义和后续核查变量 |

- 公司搜索首版面向 A 股，支持公司名称、简称与股票代码。
- 单篇研报区分已核实事实与可能判断；同机构双篇比较区分已确认变化、可能变化／待核和未变化对照。跨机构差异单独呈现，不伪装成同一家机构的前后修订。
- 研报原文中的盈利预测、评级、估值与目标价继续保留和比较。**独立预测与估值页面及主动投资估值输出已移除**；财报阅读、财务核对已合并到财报分析。
- 每次分析保存独立任务、选材版本、结果分类和证据。纠正生成新修订，原结果仍可查看；切换公司、切换板块和刷新不覆盖其他任务。
- 结果先展示自然语言摘要和有结论的分类内容，详细原文、公式和范围放在复核区域及附录。报告支持 **PDF、Word（DOCX）、HTML／打印、Excel（XLSX）、CSV、JSON**，可选择阅读版或完整附录版；结构化格式保留完整记录。

## 资料接入与分析边界

支持 PDF、DOCX、XLSX、CSV、TXT；旧 DOC／XLS 需要先转换。单文件最多 **200 MB**，单批合计 **1 GB**、最多 **20 份**，PDF 最多 **1200 页**。先保存原件再排队解析，保留失败、取消、重试、去重和原文件指纹。

本地资料、上传文件和联网候选共用选材清单。当前适配巨潮官方财报披露和东方财富公开研报目录；研报转载平台与原始券商分别标注。资料默认不勾选，推荐需要用户主动采用；失效或范围外的已选资料保留显示，解决后才能开始。下载后保留原网址、机构与日期依据；转载日期与原始发表日期分开处理。证据核验遵守每篇研报当时可用的历史日期。

扫描图片没有新增 OCR；公式保留原式和已有值，不执行宏或外部链接。非 PDF 财务主表的自动绑定仍有范围限制；缺少表头、单位、缓存值或可比期间时会保留缺口。图表局部原格支持、已核读点和最新端点覆盖分别说明，不将“零冲突”或“已上传”解释为全部识别准确。机构预测的一致与分歧描述所选原文，不代表预测必然实现或多数意见更正确。

方法说明：[财报分析](docs/analysis-methods-financial.md) · [研报综合](docs/analysis-methods-research.md) · [综合分析](docs/analysis-methods-comprehensive.md)。

最近的[全流程与专业质量自检报告](docs/全流程自检报告_20261020.html)记录六类真实试跑、独立原格复算、导出检查、已修复问题与剩余能力边界；[结构化摘要](docs/全流程自检摘要_20261020.json)供协作开发跟踪。

持续追踪样例：[海尔、美的三期主题复核](docs/two-year-tracking.md)。该工具从两年材料目录中选择有来源依据的有界批次，保留同机构前后观察、跨机构原文和后续披露候选，生成离线复核页；主题归属与判断仍需人工确认。它是单独的验收入口，尚未并入主导航。

协作开发与问题检查应先同步 GitHub 最新集成版本并保留协作者提交。**当前共同开发版本为 `main`**，已包含本轮材料筛选、结果瘦身、兼容修复、分析进度和页面性能优化。通用操作与边界见[协作说明](docs/collaboration.md)。

2026-10-21 按用户要求，将已验收的开发版本（`6dc40dc2029016311866e2f8c4a18144522bddc2`）集成至主分支，保留原主支的全部历史和协作者修改。日常在干净的 `main` 上执行 `.venv\Scripts\python.exe scripts\sync_project.py`，每步验证后推送共同主支。

| 分支 | 用途与约定 |
| --- | --- |
| [`main`](https://github.com/50pac/viewpoint-research-workbench/tree/main) | 当前共同开发版本；后续开发和检查先同步此分支 |
| [`archive/pre-slim-20261021`](https://github.com/50pac/viewpoint-research-workbench/tree/archive/pre-slim-20261021) | **减量前（原主分支归档）**，冻结于 `715a7dc5473ccb38739147a3e0873d0032802e54`；未经用户明确授权不再修改、同步更新或删除 |

归档精确保留原主支提交和 Git 历史，未在其上增加说明提交；中文名称与冻结约定记录于当前主支，当前主支的同步工具也会拒绝更新该归档，归档自身保留原版脚本，只供查阅。材料公开日期范围及期间分析的方法依据见[方法与实施范围](docs/financial-methods-reference_20261020.json)，外部数据工具的覆盖与接入评估见[MCP评估](docs/financial-data-tools-evaluation_20261020.json)。

报告期与发布日期分别显示，系统根据原格期间组织可比对照、季度及经营关系；不将全年与半年累计金额直接计算同比。综合分析同时选择财报和研报，纯多份财报在财报分析完成；旧任务兼容读取。

2026-10-20 的结果整理当时保留铜陵有色2份、海尔智家3份、美的集团3份代表结果及必要父修订；后续新分析和修订继续留存，不自动按名额删除。规则见[瘦身计划](docs/cleanup-plan_20261020.txt)。当前财报识别修复与北新路桥历史修订使用[财报修复完整快照](https://github.com/50pac/viewpoint-research-workbench/releases/tag/financial-binding-recovery-20261021)恢复，验收见[财报修复说明](docs/beixin-financial-recovery_20261021.html)。此前的[联网修复快照](https://github.com/50pac/viewpoint-research-workbench/releases/tag/online-material-recovery-20261021)与[瘦身验收预发布](https://github.com/50pac/viewpoint-research-workbench/releases/tag/maintenance-slim-20261020)继续保留。快照内的源码副本不覆盖当前 Git 源码。减量前归档保存 Git 版本，运行资料和数据库仍需对应的私有 Release 快照；独立运行的另一台设备不会自动合并或覆盖其 SQLite。

本轮[联网恢复验收](docs/online-recovery_20261021.html)记录真实取材、模型分析、生产失败任务恢复、原格核对和剩余覆盖范围。

## 上游安装与历史快照参考

以下记录原团队的历史部署方式。本地课堂版优先使用本文顶部的安装入口和课堂指南。当前上游源码仓库公开，历史资料与登录信息需单独准备。模型支持 Codex 和 Antigravity，两者分别使用设备上的命令行登录状态。

### 取得原有完整项目

项目采用 **Git 源码 + 同版本私有 Release 运行资料快照** 交付：

- Git 保存应用入口、全部源模块、测试、启动及维护脚本、依赖锁定和说明文档。
- 运行资料快照保存完整源码副本及持久资料、原件、数据库和结果，附文件清单与 SHA256，供另一台设备恢复。
- 虚拟环境、设备上的服务进程与模型登录状态需要在新设备重新准备。

在仓库的 **Releases** 页面下载同版本的完整 ZIP、SHA256 文件和清单。快照内部清单为 `snapshot-manifest.json`，记录每个文件的路径、大小、指纹与 `git/runtime` 类别。源代码日常更新走 Git，资料恢复按下文执行。两台设备和多人协作方式见[协作与迁移说明](docs/collaboration.md)。

## 首次安装：Windows + Python 3.12

先将仓库克隆到稳定、较短的本地路径，例如 `D:\viewpoint-research-workbench`。也可以通过 GitHub Desktop 的“克隆仓库”选择本仓库。以下命令均在项目根目录的 PowerShell 中执行：

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.lock
.venv\Scripts\python.exe -m pip install -e . --no-deps
```

仅安装源码可以运行程序和测试；要恢复现有财务配置引用的材料、历史分析与结果，还需要同版本运行资料快照。

### 恢复完整运行资料

首次恢复请使用尚未开始导入或分析的新克隆目录。将下面的路径替换成已下载的 ZIP 所在位置：

```powershell
.venv\Scripts\python.exe scripts\restore_runtime_snapshot.py "D:\Downloads\workbench-runtime-financial-20261021.zip" --project . --verify-only
.venv\Scripts\python.exe scripts\restore_runtime_snapshot.py "D:\Downloads\workbench-runtime-financial-20261021.zip" --project .
```

恢复工具按内部清单逐项校验，只恢复 `channel=runtime` 的资料和结果；源码使用当前 Git 版本。完全相同的现有文件会跳过，已有但内容不同的文件会拒绝覆盖。遇到冲突请先保留两边资料并按[协作说明](docs/collaboration.md)处理，不合并或覆盖正在使用的数据库。

### 准备模型环境

以下以本机已安装并登录的 Codex CLI 为例，通过既有模型接口调用。每台设备分别登录自己的模型环境；模型与可用权限以本机配置为准，账号和登录状态不随快照转移。可先检查本机接入状态：

```powershell
.venv\Scripts\python.exe scripts\probe_codex.py
```

不带 `--live` 的检查不会启动测试推理。查看既有结果和导出不需要新增模型调用；开始新的模型分析会使用该设备账号的额度。

### 启动工作台

双击项目根目录 **Start-Background.cmd**，或运行：

```powershell
.venv\Scripts\python.exe scripts\start_background.py
```

启动器等待服务就绪后打开 `http://127.0.0.1:8501/`；已有正常服务时直接复用。默认仅本机访问。关闭浏览器不会停止后台服务。Windows 托管与恢复、查看状态和主动停止的方法见[本地服务说明](docs/local-service.md)。

源码更新后，先等待分析结束，再完整重启服务：

```powershell
.venv\Scripts\python.exe scripts\start_background.py --restart --no-browser
```

进行中的任务会阻止主动重启。不要同时启动两个服务访问同一资料库，也不要仅用浏览器刷新代替启动程序。

## 开发与检查

```powershell
.venv\Scripts\python.exe -m pytest tests
.venv\Scripts\python.exe -m ruff check src scripts tests app.py
```

单元及集成测试使用临时资料和明确标识的合成模型；真实材料只读验收另有相应脚本与回执。运行含 `--live` 的工具前应确认其用途和当前模型额度。测试数量不等于财务判断准确率。

目录索引：

| 目录／文件 | 用途 |
| --- | --- |
| `app.py`、`src/viewpoint_archive/` | 网页、任务、分析、证据、复核及报告输出 |
| `tests/` | 解析、规则、流程隔离、导出和回放测试 |
| `scripts/` | 启动、诊断、验收、取材及快照恢复工具 |
| `docs/` | 使用、方法、协作与开发记录 |
| `data/`、`outputs/` | 持久资料、资料库和结果；按运行资料快照恢复 |
| `.audit/`、`artifacts/` | 验证与运行记录；具体纳入范围见快照清单 |
| `financial-workspace.json` | 财务工作区的相对路径配置 |
| `requirements.lock`、`pyproject.toml` | 锁定依赖与 Python 版本要求 |

本首读按当前三种流程整理。旧 README 已完整移存至[开发历史](docs/development-history.md)，其中旧页面名称、旧模型设置、阶段数字和未完成项仅代表当时记录。历史原件、规则与结果不因文档更新被重写。

