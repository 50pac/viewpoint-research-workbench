# 观点变迁档案的开源参考与真实样本

初次核验日期为2026-10-13；2026-10-15新增财报指标抽取调研，见下节。本文记录设计参考、拟借鉴的做法和后续验收项。参考项目的存在不代表本项目已经实现这些能力。所有项目均称开源参考，本次没有取得赛事主办方的获奖证明。早期仅通过网页读取PDF，后续已开展本地下载和真实运行，当前结果见verification.md。

## 无边框表格试验，2026-10-16

本轮继续使用已锁定的pdfplumber0.11.10，查阅[该版本官方README](https://github.com/jsvine/pdfplumber/blob/v0.11.10/README.md)，并检查本机WordExtractor参数签名。对美的两份年度原页比较lines与text策略，前者无检测表，后者出现标签拆分、年份及括号截断。试验原词、几何、完整页图和原始输出保存在`.audit/financial-tables-20261015/`，未安装新解析库或模型。

因此采用完整词捕获及有依据的行列配对，通过私有临时视图复用冻结金融规则。限定恢复三类年度利润表标签，所有派生引用回到原词；没有把text策略生成的格子当原文证据，也没有借开源项目宣称人工准确率或获奖。最终正常入口、原件回放和反例范围见`verification.md`阶段2a记录。

## 财报表格与指标抽取补充调研，2026-10-15

用户要求先看适用技能与GitHub项目，再进入开发工作流。先完成本节调研，随后用pstack how、architect、arena完成流程追踪、两份不同结构设计、独立评审和首单元实现。没有安装新解析器或下载模型权重。读取的固定提交、说明、许可证和少量源码保存在 `.audit/financial-facts-research-20261015/references/`；本财务单元的项目模型调用为0，开发工作流使用了设计与审查代理。不能将README宣称的效果视作我们材料的实测准确率。

### 已有技能

| 技能 | 可借鉴内容 | 对本项目的边界 |
| --- | --- | --- |
| financials-normalizer，Public Equity Investing插件0.1.31 | 先保留逐行原值，再规范单位、币种、期间及指标；保留来源、冲突、重述与可比性标记；有问题的行不升级为可用结论。 | 自带脚本接收已经抽出的CSV/JSON行，不负责PDF表格识别；已读源码的币种与尺度辅助偏USD/GBP/EUR，不自动解决人民币元、千元、万元、亿元；本项目还需明确单季/累计与合并/母公司。原始金额计算应独立用Decimal实现，避免直接搬用float及六位小数格式化。 |
| pdf | PDF文本与版面检查、原件渲染和视觉核对。 | 技能是操作流程，不负责财务语义；抽到了数字不代表对应的期间和账户正确。 |
| [Docling官方usage skill](https://docling-project.github.io/docling/usage/agent_skills/) | 包内自带转换、PipelineOptions、表格导出、结构化字段提取及轻量安装的分层说明；官方技能与库版本一起发布。 | 本次已读取固定提交的SKILL.md及extraction参考，没有安装。可在需要复杂表格替代解析时使用；结构化字段提取仍需另做财务语义及来源核验。 |
| [MinerU官方mineru skill](https://github.com/opendatalab/MinerU/blob/b7f3dd0c5f6e6d66a298239ffd02b328b873918e/skills/mineru/SKILL.md) | 分页读取、缓存、稳定引用定位等文档阅读操作。 | 本次仅检查说明，未执行其中安装或服务指令；需另核解析后端、模型、资源和当前附加许可，不自动成为本项目的财务核验模块。 |
| analyze-data-quality | 核粒度、重复、缺失、来源冲突与单位一致性。 | 作为局部数据风险检查使用；不把缺失当零，不把同期间不同版本直接去重。 |
| validate-data / model-audit-tieout | 从原文核对计算输入、分母、口径与勾稽关系，区分机械检查与结论支持。 | 暂借鉴核验规则；不直接启动全工作簿审计或将程序通过当人工金融正确。 |

financials-normalizer的SKILL、schema及脚本已记录本地散列；本阶段只检查和参考，没有修改或复制安装目录。

### 一手项目与固定提交

| 项目 | 本次读取提交及代码许可证 | 对应用途与选择 |
| --- | --- | --- |
| [pdfplumber](https://github.com/jsvine/pdfplumber) | `4c64b92d5caccd71c645e98e0fabb0c4dba7ff45`，MIT；已读取README、LICENSE.txt及table.py。项目依赖仍锁定0.11.10，不因调研升级。 | 直接利用Table的行、单元格、原文与bbox。作为现有文字型财报的首个试验解析器；需要识别表题、合并表头、空格及跨页，而非按固定列号取数。 |
| [Docling](https://github.com/docling-project/docling) | `6fadbae317b09c4dd4051c0f1fc1746c6baf04bc`，代码MIT；模型权重另核。 | 参考统一文档结构、表格及来源坐标。复杂表格的替代解析候选，需用同一组本地页面比较；本轮没有安装或测试其模型。 |
| [PaddleOCR / PP-StructureV3](https://github.com/PaddlePaddle/PaddleOCR/blob/dab3fe35379033fdcb2d0e9572fac0b36c9a9ebf/docs/version3.x/algorithm/PP-StructureV3/PP-StructureV3.md) | `dab3fe35379033fdcb2d0e9572fac0b36c9a9ebf`，代码Apache-2.0。 | 中文扫描件、图片表格及版面识别候选。当前16份有文字层，先针对失败页试验；不预先全量OCR，也不把项目公布的通用指标当本项目准确率。 |
| [MinerU](https://github.com/opendatalab/MinerU) | `b7f3dd0c5f6e6d66a298239ffd02b328b873918e`；本次LICENSE.md为Apache-2.0加附加条款，GitHub API标NOASSERTION。 | 复杂PDF结构化的比较候选。许可文件另有商业阈值及对外服务标识要求，不能简写成无附加条件Apache-2.0，也不沿用旧记忆的许可证。未引入。 |
| [FinRobot](https://github.com/AI4Finance-Foundation/FinRobot) | `2717499b8e30f242640af08c4ad9afd1113c2d45`，Apache-2.0，含NOTICE。 | 借鉴工具执行计算、模型解释及来源记录的分工。完整平台含多类研究、数据源和界面；本阶段不整体替换我们的本机系统，也不认为其美股案例已适配A股财报。 |
| [FinQA](https://github.com/czyssrs/FinQA/blob/main/README.md) | 仓库提交`0f16e2867befa6840783e58be38c9efb9229d742`；API标MIT，raw文件留存遇超时，README已通过网页读取。 | 借鉴支持事实、可执行计算步骤与执行结果分开评测。它不是中文PDF抽取器；本阶段不引入其数据或训练模型。 |
| [Anthropic Financial Services](https://github.com/anthropics/financial-services) | `574ed3624aebd0418c7e96cd101262f30210ab26`，Apache-2.0；读取README、LICENSE及网页中的audit-xls技能。 | 借鉴期间、单位及三表检查。其工作簿技能依赖模板或连接数据，不能直接当作中文PDF自动抽取实现；本阶段未安装。 |

### 本地六页试读与选择

试读记录为 `.audit/financial-facts-research-20261015/pdfplumber-six-page-probe.json`，只观察现有0.11.10的线条表格识别、单元格原文和坐标。该记录不是速度测试或金融准确率。

- 海尔2026Q1第1物理页可得到指标表与源单元格；海尔2025Q3第1页没有表格，表体在第2页，单位在第1页，需保留跨页关联依据。
- 海尔2025FY第10页命中“主要财务指标”相关章节，但其实际表格是公司信息；主要会计数据在第12页。不能把第一个关键词页或第一张表直接当作目标。
- 美的2026Q1第2页与2025H1第7页存在合并单元格导致的空列；美的2025FY第9页含多张公司信息表和一张财务数据表，表头与数值的几何跨列不等于相同列表索引。

阶段选择为：以financials-normalizer的可追溯及可比性约束作为数据契约，先用pdfplumber保存表格几何与原文，再由程序核对指标行、表头、单位和期间。Docling作为复杂表格比较候选，PaddleOCR作为扫描或解析失败页候选。计算采用Decimal，FinQA启发计算输入、执行步骤及结果的独立核验。候选解析失败时明确待核，不用正则在整页捞到同名数字后冒充表格绑定。

进入工作流后的验收应覆盖：人民币尺度、会计期间原文、单季/累计、合并/母公司、调整前/后、营业收入/营业总收入、跨页单位、空白与不适用、表头合并、定位回放与零分母。人工确认保持单独字段。

已完成的第一单元为原文数值候选提取，不生成完整财务事实。综合设计见 `.audit/financial-facts-research-20261015/synthesis.md`。16份财报实际检查150个候选物理页、185张检测表，保存298条观测，包含增长列与缺失状态；90条在独立尺度及人民币依据下可换算。所有记录仍为unresolved、人工pending、日期needs_date_review。跨页单位只留线索，完整起止日期、合并范围、重述语义与可比计算继续待做。每份抽一处原文区域重放通过，重复提取的内容散列一致；这不构成人工金融准确率。源码为 `financial_facts.py`、`_financial_pdf.py` 与薄CLI，完整验证和限制见 `docs/verification.md`。

## 参考项目及适用边界

| 项目 | 已核版本或提交 | 许可证与一手来源 | 具体借鉴及边界 |
| --- | --- | --- | --- |
| pdfplumber | release 页最新 v0.11.10，提交 7d4f2f5 | [仓库及 MIT 说明](https://github.com/jsvine/pdfplumber)、[发布记录](https://github.com/jsvine/pdfplumber/releases) | 使用页码、字符坐标、表格单元格和 debug_tablefinder 图层定位原文。优先解析有文字层的研报。图片页不能因提取空白而判定没有内容。 |
| Docling | release 页最新 v2.138.0，提交 a76ae4b | [MIT 文件](https://github.com/docling-project/docling/blob/main/LICENSE)、[发布记录](https://github.com/docling-project/docling/releases)、[DoclingDocument 文档](https://docling-project.github.io/docling/concepts/docling_document/) | 参考统一文档结构，将正文、页眉页脚、表格、阅读顺序、位置和来源分别保存。暂作复杂版式与扫描件的候选解析器。代码 MIT 不覆盖各模型权重，启用模型前另核许可证。 |
| STORM | release 页最新 v1.1.0，提交 e80d9bb | [MIT 文件](https://github.com/stanford-oval/storm/blob/main/LICENSE)、[仓库](https://github.com/stanford-oval/storm)、[发布记录](https://github.com/stanford-oval/storm/releases) | 参考先提出问题、从不同角度追问、记录来源，再组织结论的顺序。将追问收敛为政策、区域、产品、成本和口径问题。不能照搬开放网络长篇写作流程，官网范围、历史时间和调用上限由程序控制。 |
| LangGraph | release 页最新 langgraph 1.2.15，提交 08a3456 | [MIT 文件](https://github.com/langchain-ai/langgraph/blob/main/LICENSE)、[发布记录](https://github.com/langchain-ai/langgraph/releases)、[持久化](https://docs.langchain.com/oss/python/langgraph/persistence)、[中断](https://docs.langchain.com/oss/python/langgraph/interrupts) | 参考状态保存、恢复执行和人工修改状态。恢复时节点可能重新执行，因此下载、模型调用和历史写入要用稳定标识去重。首版可以用 SQLite 状态机实现相同约束，无须把框架加入依赖。 |
| ALCE | main 提交历史页顶部 246c476，2024-10-09 | [MIT 文件](https://github.com/princeton-nlp/ALCE/blob/main/LICENSE)、[评估源码](https://github.com/princeton-nlp/ALCE/blob/main/eval.py)、[提交记录](https://github.com/princeton-nlp/ALCE/commits/main/) | 参考将结论正确性、引用支持程度、引用覆盖和多余引用分开评估。源码会拒绝越界引用，并检查单条与联合材料是否支持句子。中文金融语义不能直接沿用其英文 NLI 结果，人工参考样本仍是验收依据。 |
| FinQA | main 提交历史页顶部 451cb83，2022-05-28 | [MIT 文件](https://github.com/czyssrs/FinQA/blob/main/LICENSE)、[数据结构和执行评估说明](https://github.com/czyssrs/FinQA)、[提交记录](https://github.com/czyssrs/FinQA/commits/main/) | 参考 supporting facts、reasoning program 和 execution answer 分开保存的结构。程序计算并记录操作数、单位和来源。原始任务基于英文财报，不能把其分数当成本项目中文研报效果。 |
| Streamlit | release 页最新 1.65.0，提交 ff22743 | [Apache-2.0 说明](https://github.com/streamlit/streamlit)、[发布记录](https://github.com/streamlit/streamlit/releases)、[AppTest 文档](https://docs.streamlit.io/develop/api-reference/app-testing) | 参考可编程界面检查，覆盖筛选、纠错提交、结果更新与异常显示。真实浏览器还需检查 PDF 页码定位、中文导出与长内容阅读。 |

版本来自本次可见的官方 release 或 commit 页面。它们是参考快照，不是本机安装版本或依赖锁定结果。ALCE 和 FinQA 的 commit 页面有缓存，本次未调用 GitHub API 进一步确认分支头。若复制代码，保留相应版权及许可证。

## 各环节的具体验收项

| 环节 | 参考 | 本项目需要通过的行为检查 |
| --- | --- | --- |
| 导入 | pdfplumber、Docling | 相同文件再次导入不重复建档。伪装为 PDF 的错误页被拒绝。文件散列、取得时间和原始来源能够追溯。扫描页明确显示待 OCR。 |
| 抽取 | pdfplumber、DoclingDocument | 抽出的引文能回到同一份 PDF 的同一页。双栏、跨行和页眉干扰不把评级或数字串到另一段。单位缺失保留未知状态。 |
| 检索 | STORM、ALCE 的 retrieval.py | 按公司、券商和历史截止日筛选后再召回。测试材料刻意加入未来披露，同一问题不能检索到未来材料。预期支持页未召回时记录检索漏失。 |
| 证据追问 | STORM、ALCE | 变化成立与解释获支持分别显示。没有再提到某观点不能自动标成撤回。词语相似但缺少因果证据时显示不足。伪造页码、拼接引文和不存在的来源标识均被拒绝。 |
| 财务计算 | FinQA | 同期、同指标、同单位、同口径才计算。亿元与百万元可以明确换算。预测值和实际值不能当作同类修订。百分比与百分点分开。基数为零或不明时不生成变动率。 |
| Agent 控制 | LangGraph | 第八次调用后不再发起模型调用。官网补查最多两轮，每轮最多三个新文件。超时留下部分结果。恢复执行不重复扣预算。纠正一个结论后只重跑受影响内容并保留旧版本。 |
| 界面 | Streamlit、STORM 的分阶段结果 | 用户能从时间轴打开前后引文及证据页。候选、待核和确认结论有明确文字。空结果、失败、预算耗尽分别显示。CSV、JSON、PDF 导出内容与复核后的版本一致。 |
| 评估 | ALCE、FinQA | 人工标注按整份报告区分开发与测试。分别报告变化召回、变化准确率、解释支持率、引用定位有效率和可比计算正确率。缺少人工标签时显示未评估，不填写零分或通过。 |

上述为拟执行检查，本文没有报告它们已经通过。

## 研报样本与日期核验

七份链接均指向国信证券作者署名的 PDF 原件镜像。镜像域名不是国信官网，不能据此声称取得时间、首次公开时刻或全文再分发许可。资料清单保留原始链接，下载环节另记 SHA-256 和取得时间。

| 公司 | 请求日期 | 原件标题 | 核验结果 |
| --- | --- | --- | --- |
| 海尔智家 | 2025-03-31 | 2024 年报点评，下半年国内外收入加速增长，四季度盈利受业务整合等扰动 | [原件第 1 页](https://pdf.dfcfw.com/pdf/H3_AP202504011649838067_1.pdf?1743520742000.pdf=)的日期、公司和券商匹配。镜像在 4 月 1 日收录。 |
| 海尔智家 | 2025-09-02 | 2025 年中报点评，内外销经营稳步向前，收入业绩增长超 10% | [原件第 1 页](https://pdf.dfcfw.com/pdf/H3_AP202509031738372559_1.pdf?1756899860000.pdf=)匹配。镜像在 9 月 3 日收录。 |
| 海尔智家 | 2025-11-03 | 2025 年三季报点评，内外销双增，盈利稳步提升 | [原件第 1 页](https://pdf.dfcfw.com/pdf/H3_AP202511041774868809_1.pdf?1762253226000.pdf=)匹配。镜像在 11 月 4 日收录。 |
| 海尔智家 | 2026-04-04 | 2025 年报点评，四季度经营有所波动，分红规划逐步提高 | [原件第 1 页](https://pdf.dfcfw.com/pdf/H3_AP202604071821038407_1.pdf)匹配。镜像在 4 月 7 日收录。 |
| 美的集团 | 2025-09-01 | 2025 年中报点评，二季度收入增长超 10%，盈利能力稳步提升 | [原件第 1 页](https://pdf.dfcfw.com/pdf/H3_AP202509021738050890_1.pdf)匹配。镜像在 9 月 2 日收录。 |
| 美的集团 | 2025-11-03 | 2025 年三季报点评，经营业绩韧性增长，B 端和 OBM 持续释放动能 | 搜索工具从[PDF 原件](https://pdf.dfcfw.com/pdf/H3_AP202511041774868842_1.pdf?1762253510000.pdf=)抽取的首页日期、公司和券商匹配。直接打开超时，完整访问和页数待下载阶段复核。与 2025-09-01 组成日期无冲突的迁移验证材料。 |
| 美的集团 | 2026-04-08 | 2025 年报点评，双轮驱动增长韧性强，股东回报稳步提升 | [PDF 原件](https://pdf.dfcfw.com/pdf/H3_AP202604081821065709_1.pdf?1775668900000.pdf=)第 1 页顶部写 2026-04-07，同页底部写 2026-04-08。日期冲突，清单保留请求日期并标记未核实，禁止静默修正。 |

美的补入 2025-11-03 研报后，可使用 2025-09-01 和 2025-11-03 两期做迁移验证。2026 年原件回顾的前值对应三季报，不能跳过中间报告后仍声称两份相邻。

## 原始披露资料

| 公司 | 报告 | 巨潮归档日期与原件 |
| --- | --- | --- |
| 海尔智家 | 2024 年年度报告 | [2025-03-28，247 页](https://static.cninfo.com.cn/finalpage/2025-03-28/1222926246.PDF) |
| 海尔智家 | 2025 年半年度报告 | [2025-08-29，197 页](https://static.cninfo.com.cn/finalpage/2025-08-29/1224609917.PDF) |
| 海尔智家 | 2025 年第三季度报告 | [2025-10-31，22 页](https://static.cninfo.com.cn/finalpage/2025-10-31/1224773819.PDF) |
| 海尔智家 | 2025 年年度报告 | [2026-03-27，245 页](https://static.cninfo.com.cn/finalpage/2026-03-27/1225038336.PDF) |
| 美的集团 | 2025 年半年度报告全文 | [2025-08-30，205 页](https://static.cninfo.com.cn/finalpage/2025-08-30/1224626720.PDF) |
| 美的集团 | 2025 年年度报告全文 | [2026-03-31，276 页](https://static.cninfo.com.cn/finalpage/2026-03-31/1225058110.PDF) |

巨潮日期为 finalpage 归档日期，不能扩展成精确的首次公开时刻。[海尔旧投资者关系页](https://smart-home.haier.com/cn/gpxx/?id=share_history)列示 2024 年报日期为 2025-03-27，与巨潮归档相差一天。两者分别保存，不覆盖源日期。[海尔官网 2025 中报原件](https://smart-home.haier.com/cn/gpxx/yjbg/P020250829389043759337.pdf)也已定位，主清单使用巨潮链接。

## 首批真实缺陷用例

1. 海尔 2025-03-31 研报第 1 页正文与预测表的 2024 年收入增速不同。保留两处原值，核对重述和口径后再解释，不能用一处数字覆盖另一处。
2. 海尔 2025 三季报披露了同一控制下合并导致同期报表重述。将原披露与重述后的比较基数分开保存，防止把口径变化识别成经营反转。证据来自[三季报原件](https://static.cninfo.com.cn/finalpage/2025-10-31/1224773819.PDF)。
3. 海尔 2025-11-03 与 2026-04-04 研报都维持评级，但后者下调盈利预测。评级不变不能推断观点未变。预计年份必须对齐后计算，不能按表格的列序对齐。
4. 美的 2026 年报研报同一页日期冲突。系统须提示复核，不能只用文件名生成确定日期。
5. 美的 2026 年报研报所列前次盈利预测与 2025 中报不同，能够在补入的 2025 三季报中找到对应前值。系统须区分本次与所选旧报告比较，以及研报作者所说的前次修订。

## 尚未完成的核验

- 原始 PDF 未下载，因此没有本地散列、下载状态或本机解析验证。
- 美的 2025-11-03 原件的首页文本已通过搜索工具核到，但直接打开超时，下载成功后再核全文及页数。
- 四期海尔和三期美的只完成源文件身份与日期检查，没有制作 40 至 60 条人工标签，也没有完成模型效果评估。
- 美的 2026 年研报日期存在原件内部冲突，仍需人工确认采用哪个日期。
- 历史精确首次公开时间未取得。只按已知日期筛选不能证明同日材料的公开先后，必要时使用前一日截止或保留待核状态。
- 本次未核验获奖案例，也未核验各开源项目在中文双栏研报上的准确率。解析器选择仍需真实样本对照。
