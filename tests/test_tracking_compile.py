import copy
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from viewpoint_archive import longitudinal_tracking as tracking


def case(identifier, marker):
    company = "海尔智家" if identifier == "haier-overseas" else "美的集团"
    return {"id": identifier, "company": company, "topic": "海外主题", "keywords": ["海外"],
            "ready": False, "request_id": identifier + ":" + marker,
            "task": {"report_material_ids": []}, "materials": [{
                "id": "same-filing-id", "kind": "disclosure", "state": "source_bound",
                "company": company, "title": marker, "institution": company,
                "path": marker + ".pdf", "sha256": "a" * 64,
                "metadata": {"published_at": "2026-08-29"}}]}


def plans():
    def plan(marker):
        return {"version": tracking.VERSION, "limitations": ["Synthetic source fixtures"],
                "cases": [case("haier-overseas", "haier-" + marker),
                          case("midea-overseas", "midea-" + marker)]}
    return plan("old"), plan("new")


def reader_for(*cases):
    existing = {value["request_id"]: "run-" + value["request_id"] for value in cases}
    return SimpleNamespace(run_for_request=existing.get)


def patch_source_and_analysis(monkeypatch):
    def document(project, material):
        return SimpleNamespace(id=material["title"], text_sha256="b" * 64,
                               pages=[SimpleNamespace(number=1, text="海外披露。")])

    def compile_case(project, reader, plan, identifier):
        selected = next(value for value in plan["cases"] if value["id"] == identifier)
        return {"case_id": identifier, "status": "completed", "plan_sha256": tracking.digest(plan),
                "run_id": reader.run_for_request(selected["request_id"]), "branches": [],
                "followup": [{"material_id": "same-filing-id", "published_at": "2026-08-29",
                              "quote": {"page": 1, "text": "海外披露。", "start": 0, "end": 5}}]}

    monkeypatch.setattr(tracking, "_execution_document", document)
    monkeypatch.setattr(tracking, "compile_case", compile_case)


def test_each_case_uses_its_actual_plan_sources_and_review_binding(tmp_path, monkeypatch):
    old, new = plans()
    before = copy.deepcopy([old, new])
    reader = reader_for(old["cases"][0], new["cases"][1])
    patch_source_and_analysis(monkeypatch)
    view, analyses = tracking.compile_cases(tmp_path, reader, [old, new])
    expected = {"haier-overseas": tracking.digest(old), "midea-overseas": tracking.digest(new)}
    assert view["case_plans"] == expected
    assert {value["case_id"]: value["plan_sha256"] for value in analyses} == expected
    assert [value["materials"][0]["title"] for value in view["cases"]] == ["haier-old", "midea-new"]
    assert view["plan_sha256"] == "" and view["selection_sha256"] == tracking.digest(expected)
    output = tmp_path / "review.html"
    context = tracking.render_review(tmp_path, output, view, analyses)
    rendered = output.read_text(encoding="utf-8")
    assert "haier-old.pdf#page=1" in rendered and "midea-new.pdf#page=1" in rendered
    assert "haier-new.pdf" not in rendered and "midea-old.pdf" not in rendered
    assert context["case_plans"] == expected and context["selection_sha256"] == view["selection_sha256"]
    assert "case_plans:context.case_plans" in rendered
    assert [old, new] == before


@pytest.mark.parametrize("with_runs", [True, False])
def test_ambiguous_versions_are_rejected_before_reading_sources(monkeypatch, with_runs):
    old, new = plans()
    reader = reader_for(old["cases"][0], new["cases"][0]) if with_runs else reader_for()
    monkeypatch.setattr(tracking, "source_view", lambda *args, **kwargs: pytest.fail("sources read before selection"))
    with pytest.raises(ValueError, match="请仅传入明确选定的计划"):
        tracking.compile_cases(Path("."), reader, [old, new], case_id="haier-overseas")


def test_same_run_with_different_followup_sources_still_requires_explicit_plan():
    old, new = plans()
    new["cases"][0]["request_id"] = old["cases"][0]["request_id"]
    reader = reader_for(old["cases"][0])
    with pytest.raises(ValueError, match="已有运行对应多个来源版本"):
        tracking.select_case_plans(reader, [old, new], case_id="haier-overseas")


def test_equivalent_case_contexts_are_order_independent_and_duplicate_plans_converge():
    old, new = plans()
    new["cases"][0] = copy.deepcopy(old["cases"][0])
    reader = reader_for(old["cases"][0])
    first = tracking.select_case_plans(reader, [old, new], case_id="haier-overseas")
    second = tracking.select_case_plans(reader, [new, old, old], case_id="haier-overseas")
    assert first == second
    assert tracking.select_case_plans(reader, [old, old], case_id="haier-overseas") == [(old, "haier-overseas")]


def test_explicit_case_selection_ignores_another_cases_ambiguous_runs():
    old, new = plans()
    reader = reader_for(old["cases"][0], old["cases"][1], new["cases"][1])
    assert tracking.select_case_plans(reader, [old, new], case_id="haier-overseas") == [(old, "haier-overseas")]
    with pytest.raises(ValueError, match="midea-overseas"):
        tracking.select_case_plans(reader, [old, new])


def test_compile_states_keep_the_selected_plan_identity(tmp_path):
    old, _ = plans()
    pending = reader_for()
    not_run = tracking.compile_case(tmp_path, pending, old, "haier-overseas")
    assert not_run["status"] == "not_run" and not_run["plan_sha256"] == tracking.digest(old)
    pending = reader_for(old["cases"][0])
    pending.replay = lambda identifier: {"status": "interrupted"}
    interrupted = tracking.compile_case(tmp_path, pending, old, "haier-overseas")
    assert interrupted["status"] == "interrupted" and interrupted["plan_sha256"] == tracking.digest(old)


def load_cli(monkeypatch, tmp_path):
    path = Path(__file__).resolve().parents[1] / "scripts/track_cases.py"
    spec = importlib.util.spec_from_file_location("tracking_compile_test_cli", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "ROOT", tmp_path)
    monkeypatch.setattr(module, "RunArchive", lambda *args, **kwargs: pytest.fail("model service constructed"))
    return module


def test_compile_cli_saves_selected_source_versions_and_structured_plan_paths(tmp_path, monkeypatch):
    old, new = plans()
    paths = [tmp_path / "old.json", tmp_path / "new.json"]
    for path, value in zip(paths, [old, new], strict=True):
        path.write_bytes(tracking.encoded(value))
    module = load_cli(monkeypatch, tmp_path)
    monkeypatch.setattr(module, "ArchiveReader", lambda root, **options: reader_for(old["cases"][0], new["cases"][1]))
    patch_source_and_analysis(monkeypatch)
    monkeypatch.setattr(sys, "argv", ["track_cases.py", "compile", "--plan", str(paths[0]), "--plan", str(paths[1])])
    module.main()
    output = tmp_path / "outputs/two-year-tracking"
    current = json.loads((output / "current-result.json").read_bytes())
    assert current["plans"] == [str(path) for path in paths]
    assert current["case_plans"] == {"haier-overseas": tracking.digest(old), "midea-overseas": tracking.digest(new)}
    source_files = list(output.glob("sources-*.json"))
    assert len(source_files) == 1
    sources = json.loads(source_files[0].read_bytes())
    assert sources["case_plans"] == current["case_plans"]
    assert [value["materials"][0]["title"] for value in sources["cases"]] == ["haier-old", "midea-new"]


def test_ambiguous_cli_keeps_existing_exports_untouched(tmp_path, monkeypatch):
    old, new = plans()
    paths = [tmp_path / "old.json", tmp_path / "new.json"]
    for path, value in zip(paths, [old, new], strict=True):
        path.write_bytes(tracking.encoded(value))
    output = tmp_path / "outputs/two-year-tracking"
    output.mkdir(parents=True)
    page = output / "材料与主题复核.html"
    page.write_bytes(b"previous review")
    module = load_cli(monkeypatch, tmp_path)
    monkeypatch.setattr(module, "ArchiveReader", lambda root, **options: reader_for(old["cases"][0], new["cases"][0]))
    monkeypatch.setattr(sys, "argv", ["track_cases.py", "compile", "--plan", str(paths[0]), "--plan", str(paths[1])])
    with pytest.raises(SystemExit) as error:
        module.main()
    assert error.value.code == 2
    assert page.read_bytes() == b"previous review" and list(output.iterdir()) == [page]
