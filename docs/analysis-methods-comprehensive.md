# 综合分析的证据裁决机制

核读日期：2026-10-19。

方法依据为 [CFA Standard V(A)：尽职调查与合理依据](https://www.cfainstitute.org/standards/professionals/code-ethics-standards/standards-of-practice-v-a)、[CFA Standard V(B)：区分事实与意见并说明重要限制](https://www.cfainstitute.org/standards/professionals/code-ethics-standards/standards-of-practice-v-b)以及[财务分析技巧](https://www.cfainstitute.org/insights/professional-learning/refresher-readings/2026/financial-analysis-techniques)。本实现吸收其来源核查、当时可用信息、多类证据结合及事实/判断分离原则；不新增投资评级或估值输出。

`build_comprehensive_interpretation(snapshot, docs=None)`只消费既有交叉核验、原格事实、财报关系和机构观点综合结果。每一篇研报以自身发表日期为界；来源当日日期没有可证明的先后顺序，采用严格早于研报的门槛。未知日期或日期冲突保留为缺口。不能用一份后来公布的年报解释更早的研究报告。

同公司、同指标、同期间的观点合并成一条主题判断，逐篇保留原文和判定：完整事实支撑、数值或背景的部分支撑、支持细节的冲突、核心证据冲突、历史背景对未来判断的支撑。附注原因、同比幅度等未证明部分不会因本期金额已核而一起通过。引文明示的年度和季度不同则拒绝套用；目标期间尚未结束，即使抽取标签误写为事实也不认证实现。

综合结论将可采用的事实范围、机构原文的共同或相反表述以及具体后续变量串联。收入关注分业务收入、销量售价、合并与汇率口径；利润关注毛利费用税率和扣非；现金关注贸易营运资金、账龄、减值及资金约束。以上是验证变量，并非未经证实的经营原因。

可连接的独立财报关系必须与主题期间相同，并且每项输入重验通过、来源当时已可获得。多个研报发表日不同，明确列出该关系可供哪些研报使用。机构数值或明确方向的差异可确认为原报告写法差异；多数票不代表正确，原文预测差异不能变成对未来实现的裁决。

对未形成裁决的内容按主题、期间和缺口原因汇总，同时保留受影响观点编号；有效结论与证据底稿分开，避免主结果大量重复“需要核验”。所有函数无模型调用和写盘副作用，历史记录不重写。
