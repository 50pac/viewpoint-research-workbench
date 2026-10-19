# 观点变迁档案

比较同一公司、同一券商前后两份研报，追踪观点变化，按各自历史日期检索公告证据，保留原文、候选结论、待核查问题和人工纠正历史。

## 运行

需要 Python 3.12。项目运行在本机网页；默认“财务核对”读取已保存材料，不调用模型。进入“分析研报”时需要已登录的 Codex CLI，模型推理需要联网并消耗 Codex 额度。无需本地模型或服务器。

首次安装：

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.lock
```

双击外层的“启动工作台.cmd”，或在项目目录运行 `Start.ps1` / `Start-Background.cmd`。三个入口统一由 Windows 当前用户任务托管，关闭启动终端后继续运行；登录时恢复，子进程退出后自动重启。首次启动会创建仅限本机访问的工作台任务，不需要密码或管理员服务。手动停止请双击“停止工作台.cmd”或运行 `Stop-Background.cmd`，停止后不会自动拉起，直至再次启动。

财务对象与图表证明会在服务进程中缓存；源码更新后请完整重启服务。项目已关闭文件热重载，避免新旧财务类型混用造成已有数值无法识别。

```powershell
.venv\Scripts\python.exe scripts/start_background.py --no-browser
```

诊断与恢复：`scripts/start_background.py --status` 查看监督状态，`--restart --no-browser` 显式重启。进行中的分析会阻止主动停止或重启，须先完成或在网页取消。慢响应不会触发强杀；异常退出保留原库，并按现有机制标记中断任务，不自动重复收费调用。8501被其他程序占用时拒绝接管。状态和日志在 `.audit/service/`；完整说明见 [本地服务与恢复](docs/local-service.md)。

网页地址为 http://127.0.0.1:8501。默认进入“财务核对”，按“公司和历史截止日 → 两侧财报 → 核验原件 → 选择两列 → 核对并试算”操作。金额、期间、主体、原文和原表页分别展示，不能计算时给出具体原因。操作与验收边界见[财务工作区说明](docs/financial-workspace.md)。

原研报流程仍按“导入资料 → 分析研报 → 结果与复核”操作。输入的日期依据、来源网址、原件和冻结文本一并留档。默认模型为 `gpt-6-astra`；可通过 `VIEWPOINT_MODEL` 环境变量指定已具备权限的其他模型。换模型会导致抽取缓存不再命中，需要重新评测效果。

`VIEWPOINT_ARCHIVE_DIR` 可指定另一份本地资料库；同一资料库只允许一个服务实例。运行命令行真实案例前，请先停止使用相同资料库的网页服务。

## 真实材料与复跑

### 全页阅读与分栏修复（2026-10-17）

新增“财报阅读”工作区，可完整读取现有财报的每个物理页，对照整理后的文字、原始行提取、原表格格槽与原页图。新导入资料默认使用坐标阅读v2，单独保存逐字坐标与原始提取；支持中文跨行接续，并避免将右栏标题插进左栏正文。每页检查字符是否遗漏或重复、数字串是否改变；图片、扫描页、未映射字符和失败的格槽解析明确待核。

```powershell
.venv\Scripts\python.exe scripts\read_financial_reports.py
.venv\Scripts\python.exe scripts\read_financial_reports.py --filing 600690-2025FY
```

结果保存在 `outputs/pdf-reading-v2/`。原PDF、旧冻结文本、旧研报结论和v1至v5财务证明分别保留；完整阅读记录不能当作全文金融含义已核准。现有核心观点模型最多选择8个线索页及2万字符，财务候选页仍有16页预算，二者不因全页留档自动扩大。范围、缓存及复核方式见[财报阅读v2说明](docs/pdf-reading-v2.md)。

### research-8.0 研究流程修正

重要主题保留完整限定与严格对照；预测只从全年合并原格选择基期。新财报准备后进入持久事实台账，附注事项与条件影响分开列示。统一证据层按本期水平、同比及每个图点分别复用；结论数按历史财务、研报修订及重要主题区分，不能作为独立投资机会数。预测估值支持逐年及分部量价假设、证伪阈值和历史案例重开。旧快照按其原版本回放，新规则生成新记录。方法与边界见 `docs/investment-mechanism-v2.html` 和 `docs/filing-ledger-and-notes-20261018.html`。

`data/sample_manifest.json` 记录已查看的公开材料链接和日期注意事项。先下载所需样本，再导入；未经核验的日期冲突材料默认不下载、不用于演示。

```powershell
.venv\Scripts\python.exe scripts\fetch_samples.py --ids haier-guosen-20251103 haier-guosen-20260404 haier-disclosure-2025q3 haier-disclosure-2025annual
.venv\Scripts\python.exe scripts\run_case.py
.venv\Scripts\python.exe scripts\run_case.py --live
```

没有 `--live` 时只导入，不调用模型。真实运行保存到 `data/archive/`，输出快照另存 `artifacts/cases/`。论文或申报书引用实测结果时，请以 [验证记录](docs/verification.md) 为准。

## 两年材料目录审查

扩展材料另存于 `data/longitudinal-20261015/`，不自动进入原分析库。公开目录响应和下载收据已在本地时，可离线复查：

```powershell
.venv\Scripts\python.exe scripts\audit_material_catalog.py --root data/longitudinal-20261015
```

该命令逐条校验目录公司、日期窗口、分页及重复项，检查PDF散列并提取全部物理页文本，保存不可变来源对象和独立审查快照。它不联网，也不调用模型。封面字符标记和文本可提取不代表身份日期、内容质量或金融判断通过。目录归档日期不自动视为首次公开日期。

本次已取得97份研报原文，基础财报收集见下方；事件公告和目录外机构仍需补齐，全部材料尚待人工确认。两年主题追踪、跨机构推理与增量更新尚未实现。范围见[扩展计划](docs/longitudinal-tracking-plan.md)和[验收约束](docs/material-quality-and-accuracy.md)。源码包不包含这些本地原文及审查对象，复查前需另行准备有权使用的材料。

基础财报另存于 `data/longitudinal-20261015/financial/`，已有两家公司各8个报告期的16份原文。准备好该目录的manifest、下载收据及raw文件后，可离线生成独立快照、全文和关键词页码索引：

```powershell
.venv\Scripts\python.exe scripts\audit_financial_filings.py
```

命令不联网、不调用模型、不改原分析库。已有6份可从原只读资料库复用完全匹配的冻结文本，其他文件实际解析。输出的章节位置和身份字符标记均为候选；数值、口径、公开日期和版本有效性仍待核。基础期间齐全不代表更正公告或完整追踪功能已完成。原文包和期间清单生成于 `outputs/`。

已有冻结财报快照后，可生成带原始单元格、坐标、表头路径、精确Decimal和未决原因的v1数值候选包（默认版本保持不变）：

```powershell
.venv\Scripts\python.exe scripts\extract_financial_facts.py
.venv\Scripts\python.exe scripts\extract_financial_facts.py --filing 600690-2025Q3 --filing 000333-2026Q1
```

v1候选包以内容散列另存 `outputs/financial-facts-20261015/`，重复执行复用同内容文件。该命令不联网、不调用项目模型、不写旧分析库。首单元限于主要指标关键词页及邻页，每份最多16页；保留增长列、空白和不适用，缺少币种、尺度或表头依据不换算。v1不自动承接跨页单位，全部数值仍未决。

使用独立v2规则识别明确期间、合并或公司列及有原文依据的人民币尺度：

```powershell
.venv\Scripts\python.exe scripts\extract_financial_facts.py --rules v2
.venv\Scripts\python.exe scripts\extract_financial_facts.py --rules v2 --filing 600690-2025Q3 --filing 000333-2026Q1
```

v2结果另存 `outputs/financial-context-20261015/`，不覆盖v1。它重新读取来源原件，每份最多16个物理页；区分营业收入与营业总收入、逐列识别合并或公司主体，支持括号负数。期间仅采用原文明确的年月区间。摘要跨页单位必须有相邻两页的完整边界证据，不能凭相同金额借用另一张表的期间或主体。裸年份、缺表头续表和证据冲突继续保留未决；未声明调整状态不代表未调整或可比。

当前16份财报的220个候选页产生55条机械绑定观测，人工确认仍为0，可靠公开日和历史可用性仍待核，网页尚未使用这些结果。保存只校验包内证据与规则重算一致；`replay_binding`会重新解析选中财报全部已捕获页并重算关系。来源核验、回放及机械绑定均不能替代金融复核，实际范围见[验证记录](docs/verification.md)。

在此基础上，v3独立增加有原文依据的年报/半年报期间证明：

```powershell
.venv\Scripts\python.exe scripts\extract_financial_facts.py --rules v3
.venv\Scripts\python.exe scripts\extract_financial_facts.py --rules v3 --filing 600690-2025FY --filing 000333-2025H1 --filing 000333-2026H1
```

结果另存 `outputs/financial-periods-20261015/`。v3保留冻结v2金融观测作为`base`，只新增期间证明及最终`meaning`，不复制金额、主体或单位计算。支持同列年月、同表明确年月、同年本报告期完整日期、会计期间小节中的无条件年度模板。比较年度使用自己列头的年份与独立年度模板；本期半年度定义不改年份支持比较半年度。未知格式、适用限制和冲突保持未决，所有定义与报表仍共用每份16页预算。

`load_fact_bundle`按精确版本载入并重算，`replay_binding`另从原冻结来源重新规划及解析全部保存页。v3的正常CLI、保存、载入、重复提取和三份材料的完整有界页回放已贯通；16份财报的215个候选页得到95条机械绑定观测。人工确认仍为0，网页尚未接入。v3未识别的美的年度利润表由下述v4单元处理。

v4增加有本页完整标题和年度／主体列头的无边框利润表恢复：

```powershell
.venv\Scripts\python.exe scripts\extract_financial_facts.py --rules v4
.venv\Scripts\python.exe scripts\extract_financial_facts.py --rules v4 --filing 000333-2024FY --filing 000333-2025FY
```

结果另存`outputs/financial-tables-20261015/`。每份材料原v3基线完整保留，恢复部分保存整页原词、坐标、列槽及来源映射，通过私有临时视图复用冻结金融解释器。仅投影营业总收入、营业收入和归母净利润三类原标签；缺位保持None，不补零或移动后列，破折号保留原状态。歧义列、未配对数字、语境限定和新单位／报表切换拒绝恢复。

实际全16份得到561条观测、288条人民币换算及119条机械绑定，其中新增24条来自美的2024FY第158物理页及2025FY第135物理页。两个年度的合并／公司、本年／上年列分别保留，2023合并列的经重列标记保持。正常CLI、精确载入、重复全批提取和两份材料的完整原件回放通过；528项测试通过，原Windows进程树取消检查仍未纳入。人工金融准确性未评估，日期资格及网页接入仍待核，详见[验证记录](docs/verification.md)。

v5增加相邻原生利润表续页的证明，仍不修改v1至v4：

```powershell
.venv\Scripts\python.exe scripts\extract_financial_facts.py --rules v5
.venv\Scripts\python.exe scripts\extract_financial_facts.py --rules v5 --filing 600690-2025Q3 --filing 600690-2025FY
```

结果另存`outputs/financial-continuations-20261016/`。完整v4留在baseline，选定结果按原顺序替换已证明的解释，不把同一金额算两次。共享证明核对真实两页、完整列槽、源列全部金融观测、财务行序和跨页前后文。只支持一跳原生利润表归母净利润；旧表题、单位和期间不搬成续页原格，金额复用既有Decimal换算。

若源页有前一张表，当前仅接受可证明已经结束的资产负债表尾及完整署名；普通说明或框内预算文字不能因位置、矩形或关键词未命中而冒充旧表。未知格式明确拒绝。JSON保存的是完整基线与证明，使用`load_fact_bundle(...).filings[i].observations`取得派生结果；新视图保留`original`，没有伪装为本地口径的`base`。真实运行范围、版本包及测试结果见[验证记录](docs/verification.md)。

## 财报历史日期与版本检索

独立历史检索入口已连接冻结财报与保存的官方目录，再按指定截止日检索原文。16份原件中13份形成文件与官方登记日的连接，3份美的早期IR原件仍待核文件一致性。原财报和v1至v5不改写，网页及原研报运行尚未接入。

同日顺序未知、未知日期、覆盖不闭合或已有适用更正时明确拒绝，未来更正不改写过去。台账构建、查询与精确回放均离线执行。登记日只有日精度，不是最早首发证明；587条官方目录记录也不等于587份PDF全文。完整命令、来源范围和拒绝规则见[按历史日期检索财报原文](docs/publication-history.md)。

## 当前边界

- 支持文字型 PDF；空白提取页标为需要 OCR。尚未实现 OCR，不能据此认定原件无内容。
- 研报文本按物理页预算提供候选，当前核心抽取上限为经营机制与地域事实8条、公司财务事实4条、预测评级3条、风险3条；显示逐组实际返回、接受与遗漏线索，不声称全文穷尽。图表另按 research-5.0 的有界图页阅读补充。
- 配对检查判断种类、业务对象、原文指标、金额或增速等量度及预测目标年；不同观察期的经营数据标为“经营事实更新”。营收口径未明时不补成营业收入；国内外联合需求风险保留整体范围。未知、漏抽或没有对应项会保留待核，不能据此确认观点新增或消失。
- 模型给出配对与历史证据评价；最终确定性分组另按原文金额绑定、限定范围及明确评级执行规则。原文可定位不等于语义、归因或未来实现已获证明。
- 公告证据由模型选择本项允许的片段编号和原文，程序从该片段绑定文档及物理页；不接受跨历史侧、未知编号或片段外文字。合法引用仍不等于语义支持已得到证明。
- 独立财报v5保留完整v4并增加限定范围的一跳原生续页；缺少独立定义的比较半年度、其他未识别格式、多跳与无边框续页、跨呈报版本可比性和网页数值比较仍待处理。财报分析页支持来源可回放的有限指标运算及补充规则，未通过口径和来源核验的项目继续待核；不对全部财务数据作覆盖保证。
- 证据不足时可补查已核验的巨潮目录，最多两轮，每轮最多三份新资料。目录覆盖有限，不是全网搜索。没有命中会保留待核查问题。
- 一次分析及其纠正后代共享八次模型尝试；失败也计入。网页默认每次执行五分钟，保存未完成内容。命令行批量复核可显式设置 `--timeout 900`（秒，最多1800），上限写入新快照；延长复核不代表五分钟现场性能通过。冷启动与已缓存运行分开记录。
- 人工纠正会重新判断所选观点及其证据，其他条目保留原样。失败时显示未完成，旧版可查看，不会替换原任务。
- 当前使用第4版快照与来源量度规则；第1至3版仍可读取及导出，但不能直接按新版局部纠正，需要重新完整分析，两版结果分别保存。
- 导出与存档核验不调用模型。重新分析仍可能产生不同候选结论；冻结快照复读不等于重新推理结果完全一致。

## 验证与项目材料

```powershell
.venv\Scripts\python.exe -m pytest tests --basetemp=tmp/pytest-manual
.venv\Scripts\python.exe -m ruff check src scripts tests app.py
```

Windows 子进程取消测试需要能结束自身创建的进程树。某些受限运行环境会禁止该操作；失败不能解释为取消已验证。

- [方案与约束](docs/project-brief.md)
- [架构与责任边界](docs/architecture.md)
- [开源参考及许可证](docs/references-research.md)
- [评测与人工标注说明](docs/evaluation.md)
- [当前验证结果](docs/verification.md)

第三方模型权重不随项目交付。研报与公告版权归原权利人，仓库仅列来源和下载脚本；本地原件、模型日志及资料库默认不纳入源码包。日志包含用于分析的原文片段，分享前应按材料使用范围核查。
# 财报分析与模型时限优化

工作台新增“财报分析”：先核验历史资格和原件，再给出每项金额变化、不可比原因或证据缺口；支持下载分析报告。已有“财务核对”和旧记录保持可用。研报模型改为原文片段选择、分步限时、分批核查及完整输入缓存，超时仍保留已完成的引文和逐项结论。使用与范围见[分析机制说明](docs/analysis-engine-v3.md)。



## 研报分析受阻优化

结果页可从旧任务创建新版完整分析，保留历史记录；新增正文预测逐年对照、局部差异分类、指标优先检索和逐项缺口说明。范围及核验方法见 [research-review-v4.md](docs/research-review-v4.md)。


## 结论确定性与图表覆盖

research-5.0 将结果分成“已确认变化”和“可能变化／待核”，未变化项目单列对照；限定预测保留约束，证据保留完整句和表格行。财报分析增加来源可回放的财务补充与全表索引，研报图表增加有预算的视觉阅读。范围与限制见 [research-review-v5.md](docs/research-review-v5.md)。
