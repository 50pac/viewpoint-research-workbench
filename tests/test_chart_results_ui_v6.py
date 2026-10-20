"""Real Streamlit rendering of grounded chart results and their residual scope."""
from __future__ import annotations

from pathlib import Path

from streamlit.testing.v1 import AppTest
from test_exports_chart_v6 import snapshot_for_cost

APP = Path(__file__).resolve().parents[1] / "app.py"


def text_of(test):
    return "\n".join(str(element.value) for kind in ("caption", "markdown", "info", "success", "warning")
                     for element in getattr(test, kind))


def ui_for(snapshot, *, helper=None, root=None):
    rendering = (f'render["{helper}"](Archive(), SNAPSHOT, SNAPSHOT["chart_review"]["observations"][0], {{}})'
                 if helper else 'render["results_page"](Archive())')
    source = f'''
import copy
from pathlib import Path
import runpy
from viewpoint_archive.research_review import analysis_revision
SNAPSHOT = {snapshot!r}
SNAPSHOT["analysis_revision"] = analysis_revision()
render = runpy.run_path({str(APP)!r}, run_name="chart_ui_test")
class Archive:
    root = Path({str(root or APP.parent)!r})
    def runs(self): return [copy.deepcopy(SNAPSHOT)]
    def read(self, key): return copy.deepcopy(SNAPSHOT)
    def documents(self): return []
    def export_snapshot(self, key): return copy.deepcopy(SNAPSHOT)
    def replay(self, key): return copy.deepcopy(SNAPSHOT)
{rendering}
'''
    return AppTest.from_string(source, default_timeout=30).run()


def test_results_show_verified_chart_value_and_residual_scope_without_pending_duplication():
    snapshot = snapshot_for_cost(8520000000)
    snapshot["chart_review"]["observations"][0]["title"] = "图5：公司毛利率"
    snapshot["chart_review"]["value_readouts"] = [{"id": "ui-readout", "title": "毛利结构",
        "conclusion": "毛利留存比例下降，已给出原格计算。"}]
    test = ui_for(snapshot)
    assert not test.exception and not test.error
    assert next(metric.value for metric in test.metric if metric.label == "已确认的证据变化条目") == "1"
    assert next(metric.value for metric in test.metric if metric.label == "可能变化／待核") == "0"
    assert "下降1.00个百分点" in text_of(test)
    assert "毛利环节承压" in text_of(test)
    assert "不是未来盈利预测" in text_of(test)
    assert "毛利结构：毛利留存比例下降" in text_of(test)
    assert any("原格局部已核对" in expander.label for expander in test.expander)
    assert not any("图表待核" in expander.label for expander in test.expander)
    assert not any("尚无可展示的观点结果" in element.value for element in test.info)
    test.radio(key="conclusion-category-chart-export-v6").set_value("可能变化／待核").run()
    assert not test.exception and not test.error
    assert any("原格局部已核对" in expander.label for expander in test.expander)


def test_results_show_source_version_difference_beside_preserved_arithmetic():
    from test_chart_pending_review import version_difference_snapshot
    test = ui_for(version_difference_snapshot())
    assert not test.exception and not test.error
    assert next(metric.value for metric in test.metric if metric.label == "已确认的证据变化条目") == "2"
    assert next(metric.value for metric in test.metric if metric.label == "可能变化／待核") == "1"
    test.radio(key="conclusion-category-chart-export-v6").set_value("可能变化／待核").run()
    assert not test.exception and not test.error
    displayed = text_of(test)
    assert "来源版本差异待核" in displayed
    assert "29.00%" in displayed and "29.1%" in displayed
    assert "局部算术结论继续保留" in displayed


def test_partial_chart_ui_shows_conflicting_numbers_and_estimation_range():
    snapshot = snapshot_for_cost()
    point = snapshot["chart_review"]["observations"][0]["series"][0]["points"][0]
    point.update({"approximate": True, "read_method": "axis_estimate", "lower": "28", "upper": "30"})
    test = ui_for(snapshot, helper="show_chart_observation")
    assert not test.exception and not test.error
    assert any("图点与原格有差异" in warning.value for warning in test.warning)
    assert "超出已核对范围" in text_of(test)
    assert "全历史走势" in text_of(test)
    assert len(test.dataframe) == 2
    points = test.dataframe[0].value
    assert points.iloc[0]["原格值"] == "25.00"
    estimates = test.dataframe[1].value
    assert estimates.iloc[0]["估读下限"] == "28" and estimates.iloc[0]["估读上限"] == "30"


def test_original_chart_preview_still_requires_source_integrity(tmp_path):
    snapshot = snapshot_for_cost()
    observation = snapshot["chart_review"]["observations"][0]
    source = observation["source"]
    source["image_path"] = str(tmp_path / "outside-preview-folder.png")
    snapshot["chart_review"]["images"] = [{**source, "image_id": "image-1"}]
    test = ui_for(snapshot, helper="show_chart_observation", root=tmp_path)
    assert not test.exception and not test.error
    test.checkbox(key="chart-reading-chart-export-v6-chart-13").check().run()
    assert not test.exception
    assert any("图表来源校验未通过" in error.value for error in test.error)


def test_legacy_visual_card_remains_readable_without_new_grounding():
    snapshot = {"id": "legacy-ui", "chart_review": {"observations": [{"chart_id": "chart-old", "title": "旧图",
        "unit": "%", "period": "2024", "reading": "旧版视觉观察", "scope": "视觉线索仍未核对原格。",
        "source": {"document_id": "old", "title": "旧研报", "page": 3},
        "points": [{"period": "2024", "value": "10", "approximate": True}]}]}}
    test = ui_for(snapshot, helper="show_chart_observation")
    assert not test.exception and not test.error
    assert any("历史视觉线索" in expander.label for expander in test.expander)
    assert "旧版视觉观察" in text_of(test)
    assert "近似" in text_of(test)
