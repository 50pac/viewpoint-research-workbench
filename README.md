# 观点变迁投研工作台

面向上市公司资料研究的本地工作台。围绕同一家公司读取财报与研报，核对数据、比较观点、汇总不同机构的认识与分歧，并保存可追溯的原文证据和复核历史。

当前主导航为 **财报分析、研报分析、综合分析**。统一操作顺序是：

**选择分析模式 → 搜索目标公司 → 准备并选定资料 → 开始分析 → 本次结果与复核 → 下载或打印报告**

## 主要功能

| 分析模式 | 可选主要资料 | 一次任务的结果 |
| --- | --- | --- |
| 财报分析 | 一份主财报，可增加一份对比财报 | 财报阅读、原格核对、财务指标与变化、现金及营运资金关系、附注事项、证据位置与未覆盖范围 |
| 研报分析 | 同公司一至六份研报 | 单篇解读；同机构前后两篇比较；多篇及跨机构共同认识、列示预测差异、方向分歧、不可比口径和独家观点 |
| 综合分析 | 一份或两份财报，以及同公司一至六份研报 | 财务事实与研报判断交叉核验，区分一致、冲突及依据不足，并说明经营含义和后续核查变量 |

- 公司搜索首版面向 A 股，支持公司名称、简称与股票代码。
- 单篇研报区分已核实事实与可能判断；同机构双篇比较区分已确认变化、可能变化／待核和未变化对照。跨机构差异单独呈现，不伪装成同一家机构的前后修订。
- 研报原文中的盈利预测、评级、估值与目标价继续保留和比较。**独立预测与估值页面及主动投资估值输出已移除**；财报阅读、财务核对已合并到财报分析。
- 每次分析保存独立任务、选材版本、结果分类和证据。纠正生成新修订，原结果仍可查看；切换公司、切换板块和刷新不覆盖其他任务。
- 结果先展示自然语言摘要和有结论的分类内容，详细原文、公式和范围放在复核区域及附录。报告支持 **PDF、Word（DOCX）、HTML／打印、Excel（XLSX）、CSV、JSON**，可选择阅读版或完整附录版；结构化格式保留完整记录。

## 资料接入与分析边界

支持 PDF、DOCX、XLSX、CSV、TXT；旧 DOC／XLS 需要先转换。单文件最多 **200 MB**，单批合计 **1 GB**、最多 **20 份**，PDF 最多 **1200 页**。先保存原件再排队解析，保留失败、取消、重试、去重和原文件指纹。

可从资料库选材、主动上传，或联网检索受支持的巨潮、交易所、公司及公开研报来源。网上候选先供选择，下载后保留原网址、机构与日期依据；转载日期与原始发表日期分开处理。证据核验遵守每篇研报当时可用的历史日期。

扫描图片没有新增 OCR；公式保留原式和已有值，不执行宏或外部链接。非 PDF 财务主表的自动绑定仍有范围限制；缺少表头、单位、缓存值或可比期间时会保留缺口。图表局部原格支持、已核读点和最新端点覆盖分别说明，不将“零冲突”或“已上传”解释为全部识别准确。机构预测的一致与分歧描述所选原文，不代表预测必然实现或多数意见更正确。

方法说明：[财报分析](docs/analysis-methods-financial.md) · [研报综合](docs/analysis-methods-research.md) · [综合分析](docs/analysis-methods-comprehensive.md)。

## 取得完整项目

项目采用 **Git 源码 + 同版本私有 Release 运行资料快照** 交付：

- Git 保存应用入口、全部源模块、测试、启动及维护脚本、依赖锁定和说明文档。
- 运行资料快照保存完整源码副本及持久资料、原件、数据库和结果，附文件清单与 SHA256，供另一台设备恢复。
- 虚拟环境、设备上的服务进程与模型登录状态需要在新设备重新准备。

在仓库的 **Releases** 页面下载同版本的完整 ZIP、SHA256 文件和清单。快照内部清单为 `snapshot-manifest.json`，记录每个文件的路径、大小、指纹与 `git/runtime` 类别。源代码日常更新走 Git，资料恢复按下文执行。两台设备和多人协作方式见[协作与迁移说明](docs/collaboration.md)。

## 首次安装：Windows + Python 3.12

先将仓库克隆到稳定、较短的本地路径，例如 `D:\viewpoint-research-workbench`。也可以通过 GitHub Desktop 的“克隆仓库”选择本私有库。以下命令均在项目根目录的 PowerShell 中执行：

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.lock
.venv\Scripts\python.exe -m pip install -e . --no-deps
```

仅安装源码可以运行程序和测试；要恢复现有财务配置引用的材料、历史分析与结果，还需要同版本运行资料快照。

### 恢复完整运行资料

首次恢复请使用尚未开始导入或分析的新克隆目录。将下面的路径替换成已下载的 ZIP 所在位置：

```powershell
.venv\Scripts\python.exe scripts\restore_runtime_snapshot.py "D:\Downloads\workbench-full-snapshot-20261019.zip" --project . --verify-only
.venv\Scripts\python.exe scripts\restore_runtime_snapshot.py "D:\Downloads\workbench-full-snapshot-20261019.zip" --project .
```

恢复工具按内部清单逐项校验，只恢复 `channel=runtime` 的资料和结果；源码使用当前 Git 版本。完全相同的现有文件会跳过，已有但内容不同的文件会拒绝覆盖。遇到冲突请先保留两边资料并按[协作说明](docs/collaboration.md)处理，不合并或覆盖正在使用的数据库。

### 准备模型环境

新模型分析使用本机已安装并登录的 Codex CLI，通过既有模型接口调用。每台设备分别登录自己的模型环境；模型与可用权限以本机配置为准，账号和登录状态不随快照转移。可先检查本机接入状态：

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

