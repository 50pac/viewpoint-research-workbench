# 按历史日期检索财报原文

这条独立命令行流程把冻结财报原件与保存的官方公告目录连接，再按指定日期检索原文。网页和旧研报任务还没有接入这条流程。

## 当前材料范围

官方捕获窗口为2024-10-01至2026-10-16，来源为巨潮资讯公开公告接口。海尔全公告261条，美的326条，共587条目录记录，并非587份PDF全文。另有定期报告目录15条和13条作交叉核对。当前闭合抓取分别使用9页、11页全公告响应；失败和重复分页的前两次捕获仍单独保留。

16份原财报中，11份原下载网址与对应官方附件网址相同。5份异源材料另下载官方附件核字节，2份与原件相同，3份不同。因此13份形成文件与登记日的连接，3份继续为`byte_link_unproven`：美的2024Q3、2024FY、2025Q1。不同字节不直接证明财务内容不同，也不按同名报告合并。5份官方附件另存，不覆盖原件。

目录观测日不是披露日。登记日只取官方响应的`announcementTime`，转换为北京时间日期，不从报告期、附件路径、抓取时间或原文元数据猜日期。该日不是最早首发时间的证明，也不能证明同网址在登记日与当前抓取时的字节始终未变。

## 生成不可变台账

在项目目录运行以下命令。命令只读取本地证据，不联网，也不调用项目模型。

```powershell
.venv\Scripts\python.exe scripts\publication_history.py `
  --financial-root data/longitudinal-20261015/financial `
  --evidence-root data/publication-history-20261016 build `
  --snapshot snapshots/20261015T101305Z-7963c907.json `
  --snapshot-sha256 6ea8e8c90f219a997c917eb847af8981462374940a748570f9f3f7809659b324 `
  --capture captures/20261016T055335Z-aa5960b2/capture.json `
  --capture-sha256 c657ba051e99621923f216ea30f34647a74caa9923c8776f03f9ca326c19ec62 `
  --links links/20261016T055627Z-9910b9c3/links.json `
  --links-sha256 dfdeb0fbac7590d66f4d7bbf9c258c8096c240a6d9280eb71da4bda82586f801 `
  --output outputs/publication-history-20261016
```

输出JSON中的`ledger`是按内容散列命名的文件，`materials`为16，`byte_links`为13。原财报包、Source与Document不改写。台账及查询收据通过同目录临时文件完整写入后发布；重复保存相同内容不改原文件，已有坏文件不覆盖。

## 查询并回放

将生成的台账完整路径填入`$historyLedger`。`--limit`范围为1至100。

```powershell
$historyLedger = 'outputs/publication-history-20261016/publication-c58de39dd8e2d41ed6f4e7839f60f5830b478d8f6e23c833048b87034e192516.json'
.venv\Scripts\python.exe scripts\publication_history.py `
  --financial-root data/longitudinal-20261015/financial `
  --evidence-root data/publication-history-20261016 search `
  --ledger $historyLedger --query 营业收入 --company 海尔智家 `
  --cutoff 2025-03-29 --limit 3 --output outputs/publication-history-20261016/my-search.json
.venv\Scripts\python.exe scripts\publication_history.py `
  --financial-root data/longitudinal-20261015/financial `
  --evidence-root data/publication-history-20261016 replay `
  --ledger $historyLedger --search-result outputs/publication-history-20261016/my-search.json
```

查询每次重新读取并核对财报快照、清单、下载收据、原PDF、冻结文本、官方响应和替代附件，重建台账后才检索。结果保留全部16份材料的决定，以及命中原文、物理页、字符位置、原文件摘要与官方事件绑定。旧文本内容保持冻结，不在此步骤重新解析全部PDF页面。

回放给出`matches`、`mismatch`或`unavailable`。指定查询收据时，回放还会按原参数重新查询并精确比较全部结果。收据摘要覆盖查询参数，不能只改条数或日期。摘要是内部完整性校验，不是官方签名；即使重新计算摘要，伪造引文仍会与实际重跑结果冲突。回放不会重新访问官网，也不等于重新联网核实。

## 拒绝规则

- 公告登记日必须早于截止日。同日原件或相关变更的先后顺序未知，不能放行。
- 全公告目录须覆盖原件登记日至截止日，且截止日早于捕获观测日。当前捕获允许检验至2026-10-15，不能证明2026-10-16整天完整。
- 未知登记日、文件连接未证明、缺页、重复页、不同发行人混入、请求筛选不一致或目录计数冲突，都不会转成可用证据。
- 截止前有另一全文、修订全文或适用更正公告时，该报告族拒绝使用。首单元不自动推断替换关系。未来更正不改写更早日期的判断。
- 无明确期间的财务更正或会计差错信号保留为发行人范围的待核项。纯制度、章程、摘要、英文和审计文件不作为财报全文；混合标题中的实际财报更正不能被这些词遮蔽。

这些规则只处理文件、登记日、限定目录范围和保守版本资格。人工身份确认、金融含义、跨呈报数值可比性、97份机构研报日期及整体准确率另行核查。A/B/C审核表在本阶段未读取或导入。

真实入口的10组查询、原始数据保护与实现摘要见`artifacts/publication-history-audit.json`。自动化检查与独立反例的最终结果以[验证记录](verification.md)为准。
