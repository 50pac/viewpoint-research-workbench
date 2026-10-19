# 使用海尔、美的持续追踪样例

这组样例围绕海尔的海外经营、美的的海外自主品牌，连接原文、同机构三期观察、另一机构对照和后续财报。材料窗口为2024-10-15至2026-10-15。分析截止2026-10-19，目录尾部四天尚待补查。

## 先看复核页面

在恢复资料快照的项目中，打开 `outputs/two-year-tracking/材料与主题复核.html`。页面附有原PDF对应页链接，需保留页面与项目资料的相对位置。材料清单列出全部97篇研报与16份财报，来源核验通过不代表金融判断准确。

首批每家公司选国信证券2024年11月、2025年9月和11月三期，再加山西证券2025年9月研报。首选的2026年国信、开源研报出现双重日期，继续保留在未决清单。三期样例没有覆盖两年全程，后续2026年财报另列为验证候选。

逐条打开PDF，对照原句、业务对象、期间、金额与单位，检查是否混入其他栏位或相关研报标题。旧解析片段保留原始混排，不能据此直接确认观点。模型分析引文与原始检索片段分别标注。

选择审核结果并填写理由。填写复核人后，点击**下载本次审核意见**，保存JSON文件。文件携带页面版本、原文位置、运行和观点编号。下载前页面输入只保留在浏览器中，关闭页面会丢失。页面刷新产生的新版本需重新核对，旧意见不能自动套用。

人工确认原文与主题不等于确认因果或投资判断。尚未审阅的条目继续保持未审核。

## 重新生成与运行

按README安装环境、恢复资料后，在项目根目录执行：

```powershell
.venv\Scripts\python.exe scripts\track_cases.py prepare
```

该命令不调用模型。输出不可变的 `plan-指纹.json`、`sources-指纹.json` 和复核页面。保留命令打印的计划路径。旧目录的解析文本继续保留；入选材料另存当前解析器的执行文本，计划绑定两份文本与PDF指纹。执行时逐项核对，不能以同一个PDF替代解析版本检查。

每次指定一家公司的一个批次。将下例的计划路径替换为实际输出：

```powershell
.venv\Scripts\python.exe scripts\track_cases.py run --plan outputs/two-year-tracking/plan-指纹.json --case haier-overseas --max-attempts 16
.venv\Scripts\python.exe scripts\track_cases.py run --plan outputs/two-year-tracking/plan-指纹.json --case midea-overseas --max-attempts 16
```

这一步使用本机Codex CLI账号，消耗该账号额度，沿用模型及推理强度配置。每家公司上限16次尝试，包括失败；两个首批任务合计至多32次。一次任务限四篇研报、两份主财报，少量历史辅助财报只供文本核查。原格计算证明的范围单列。

使用同一冻结计划重复执行会返回已有任务，不自动重试失败任务。模型、代码或实际解析文本与计划不一致时，禁止创建新分析；先重新生成计划。旧结果仍可回放。

分析结束后导出：

```powershell
.venv\Scripts\python.exe scripts\track_cases.py compile --plan outputs/two-year-tracking/plan-指纹.json
```

如果两个样例在不同代码版本下运行，重复传入各自计划：

```powershell
.venv\Scripts\python.exe scripts\track_cases.py compile --plan outputs/two-year-tracking/plan-旧指纹.json --plan outputs/two-year-tracking/plan-新指纹.json
```

每个案例保留自己的计划与运行指纹。`compile`使用只读入口，不初始化模型服务、不改写旧任务。导出会生成新结果版本并更新复核页面。

## 审核重点

同机构三期原句先逐条确认属于同一主题，再判断延续、修订或事实更新。不同年度、季度、累计区间、归母与扣非、金额与增速不能直接配成数值修订。未知、约数、范围和条件预测不计算普通精确差额。

横向对照保留各机构的日期和信息集。整个任务的共识或分歧只作为背景，不自动归入海外主题。关键词匹配和三个日期仅称候选，人工通过前不称已确认主题链。

历史依据必须早于研报的标示日期，同日先后未知。后来的财报放在后续验证区，不能改变当时已知的材料。后续增长也不能单独证明原先的原因解释正确。

完整设计见 [实现契约](two-year-tracking-design.md)。代码与资料的迁移见 [协作说明](collaboration.md)。
