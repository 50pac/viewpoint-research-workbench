"""Review triage only orders human attention; it never changes a saved status."""
import copy

from viewpoint_archive.review_triage import LIMIT, build_review_triage


def view(title, category, *, module="财报分析", text="正文", scope="", evidence=(), fact_status="", ref=""):
    return {"title": title, "category": category, "module": module, "text": text, "scope": scope,
            "evidence": list(evidence), "fact_status": fact_status, "ref": ref or title, "period": "2026年前三季度"}


def brief(*rows, notes=0):
    return {"conclusions": list(rows), "working_notes": [{"ref": f"N{i}"} for i in range(notes)]}


def test_settled_review_and_no_action_are_counted_separately_and_input_is_untouched():
    data = brief(
        view("营业收入", "已确认变化", evidence=["p3"]),
        view("流动比率", "可能变化／待核", fact_status="calculated"),
        view("原文数字交叉核对", "机构分歧", module="综合交叉验证", text="研报3.42%，财报复算3.56%"),
        view("中收提速", "证据不足", module="综合交叉验证", scope="依据不足原因：缺材料（可补）（缺 2026年半年度报告 财报）"),
        view("2027年预测", "证据不足", module="综合交叉验证", scope="依据不足原因：材料本身无此数据。"),
        view("渠道改革", "可能判断／待核", module="单篇研报"),
        notes=3)
    before = copy.deepcopy(data)
    triage = build_review_triage(data)
    assert data == before
    assert (triage["settled"], triage["review"], triage["no_action"]) == (2, 3, 4)
    # Conflict first, then a gap closed by adding a filing, then a candidate judgement.
    assert [item["title"] for item in triage["items"]] == ["原文数字交叉核对", "中收提速", "渠道改革"]
    assert triage["items"][0]["category"] == "研报与财报冲突"
    assert "补入" in triage["items"][1]["action"]


def test_internal_conflicts_and_unfinished_model_checks_get_their_own_advice():
    triage = build_review_triage(brief(
        view("地区业务毛利", "有冲突", text="相同原件业务分类存在不同列示候选"),
        view("收入驱动", "证据不足", module="综合交叉验证", text="未取得通过引用核验的模型评价。",
             scope="依据不足原因：缺材料（可补）")))
    first, second = triage["items"]
    assert first["category"] == "资料内列示冲突" and "同一份资料" in first["action"]
    # A model step deadline is not a missing filing.
    assert "重新核对" in second["action"] and "补入" not in second["action"]


def test_an_institutional_disagreement_is_a_finding_not_a_review_item():
    triage = build_review_triage(brief(view("目标价", "机构分歧", module="机构观点综合")))
    assert triage["review"] == 0 and triage["settled"] == 1


def test_the_list_is_capped_and_duplicates_are_shown_once():
    rows = [view(f"判断{i}", "可能判断／待核") for i in range(LIMIT + 3)]
    rows.append(view("判断0", "可能判断／待核", ref="again"))
    triage = build_review_triage(brief(*rows))
    assert triage["review"] == LIMIT + 3
    assert len(triage["items"]) == LIMIT and triage["omitted"] == 3


def test_empty_result_needs_no_review():
    triage = build_review_triage(brief())
    assert (triage["settled"], triage["review"], triage["no_action"], triage["items"]) == (0, 0, 0, [])
