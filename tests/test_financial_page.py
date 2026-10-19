"""Session lifecycle doubles and Streamlit AppTest; not browser/download verification."""

from __future__ import annotations

import hashlib
from datetime import date
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest
from test_financial_workspace import _build_case

from viewpoint_archive import financial_page

ROOT = Path(__file__).resolve().parents[1]


class _Owner:
    """Only tests revocation; it does not pretend to validate financial sources."""

    def __init__(self):
        self.active = True
        self.clears = 0

    def clear(self):
        self.active = False
        self.clears += 1

    def download(self):
        if not self.active:
            raise ValueError("revoked artifact")
        return b"previous artifact"


def _old_state(owner, config):
    return {"financial_owner": owner, "financial_token": "old-token",
            "financial_prepared": "old-prepared", "financial_prepare_key": "old-prepare-key",
            "financial_pending": "old-pending", "financial_error": "old-error",
            "financial_config_identity": (str(config.resolve()), hashlib.sha256(config.read_bytes()).hexdigest()),
            "unrelated_user_state": "preserved"}


@pytest.mark.parametrize("failure", ["missing", "unreadable"])
def test_new_unreadable_config_revokes_old_owner_before_returning_error(tmp_path, monkeypatch, failure):
    old_config = tmp_path / "old-config.json"
    old_config.write_bytes(b"old configuration")
    owner = _Owner()
    assert owner.download() == b"previous artifact"
    state = _old_state(owner, old_config)
    monkeypatch.setattr(financial_page.st, "session_state", state)
    new_config = tmp_path / "new-config.json"
    if failure == "unreadable":
        new_config.write_bytes(b"new configuration")
        original_read = Path.read_bytes

        def denied(path):
            if path == new_config:
                raise PermissionError("injected unreadable configuration")
            return original_read(path)

        monkeypatch.setattr(Path, "read_bytes", denied)
    with pytest.raises(OSError):
        financial_page._workspace(new_config)
    assert owner.clears == 1
    with pytest.raises(ValueError, match="revoked"):
        owner.download()
    assert state == {"unrelated_user_state": "preserved"}


@pytest.mark.parametrize("same_path", [False, True])
def test_config_replacement_clears_the_old_owner_before_opening_new_owner(tmp_path, monkeypatch, same_path):
    old_config = tmp_path / "old-config.json"
    old_config.write_bytes(b"old configuration")
    old_owner, new_owner = _Owner(), _Owner()
    state = _old_state(old_owner, old_config)
    new_config = old_config if same_path else tmp_path / "new-config.json"
    new_config.write_bytes(b"changed configuration")
    monkeypatch.setattr(financial_page.st, "session_state", state)

    def open_new(path):
        assert path == new_config
        assert not old_owner.active
        assert "financial_token" not in state and "financial_prepared" not in state
        return new_owner

    monkeypatch.setattr(financial_page.FinancialWorkspace, "open", open_new)
    assert financial_page._workspace(new_config) is new_owner
    assert old_owner.clears == 1 and not old_owner.active
    with pytest.raises(ValueError, match="revoked"):
        old_owner.download()
    assert "financial_prepare_key" not in state and "financial_pending" not in state
    assert state["unrelated_user_state"] == "preserved"
    assert financial_page._workspace(new_config) is new_owner
    assert new_owner.clears == 0


def test_leaving_financial_page_revokes_previous_artifact_and_pending_action(tmp_path, monkeypatch):
    config = tmp_path / "config.json"
    config.write_bytes(b"configuration")
    owner = _Owner()
    state = _old_state(owner, config)
    monkeypatch.setattr(financial_page.st, "session_state", state)
    financial_page.leave_financial_page()
    assert not owner.active and owner.clears == 1
    with pytest.raises(ValueError, match="revoked"):
        owner.download()
    assert "financial_token" not in state and "financial_pending" not in state
    assert state["unrelated_user_state"] == "preserved"


def _production_app_with_archive_sentinel():
    """Exercise the retained legacy receipt component; navigation is covered separately."""
    import os
    from pathlib import Path
    import streamlit as st
    from viewpoint_archive.financial_page import financial_page
    st.set_page_config(layout="wide")
    financial_page(Path(os.environ.get("VIEWPOINT_FINANCIAL_CONFIG") or Path.cwd() / "financial-workspace.json"))


def _assert_clean(test):
    assert not test.exception
    assert not test.error
    assert test.session_state.get("archive_factory_calls", 0) == 0


def _selectbox(test, label):
    return next(widget for widget in test.selectbox if widget.label == label)


def test_apptest_default_real_financial_config_avoids_archive_and_switches_company_date_material(monkeypatch):
    monkeypatch.delenv("VIEWPOINT_FINANCIAL_CONFIG", raising=False)
    assert (ROOT / "financial-workspace.json").is_file()
    test = AppTest.from_function(_production_app_with_archive_sentinel, default_timeout=60).run()
    _assert_clean(test)
    assert test.selectbox(key="financial_company").options == ["海尔智家", "美的集团"]
    owner = test.session_state["financial_owner"]
    assert owner.root == ROOT
    assert owner.config_ref.path == "financial-workspace.json"
    test.selectbox(key="financial_company").set_value("美的集团").run()
    _assert_clean(test)
    assert _selectbox(test, "基准列所在财报").value.startswith("000333-")
    assert _selectbox(test, "对照列所在财报").value.startswith("000333-")
    test.date_input(key="financial_cutoff").set_value(date(2026, 4, 1)).run()
    _assert_clean(test)
    assert test.date_input(key="financial_cutoff").value == date(2026, 4, 1)
    _selectbox(test, "基准列所在财报").set_value("000333-2026H1").run()
    _assert_clean(test)
    assert _selectbox(test, "基准列所在财报").value == "000333-2026H1"
    assert any("晚于" in element.value or "截止" in element.value for element in test.caption)


def test_apptest_date_change_revokes_real_small_service_result_and_download_controls(tmp_path, monkeypatch):
    case = _build_case(tmp_path / "small-real-workspace")
    monkeypatch.setenv("VIEWPOINT_FINANCIAL_CONFIG", str(case.root / "workspace.json"))
    test = AppTest.from_function(_production_app_with_archive_sentinel, default_timeout=60).run()
    _assert_clean(test)
    owner = test.session_state["financial_owner"]
    view = owner.review(case.selection)
    test.session_state["financial_token"] = view.token
    test.run()
    _assert_clean(test)
    assert any(metric.value == "250.00" or metric.value == "250" for metric in test.metric)
    assert test.get("download_button")
    test.date_input(key="financial_cutoff").set_value(date(2025, 3, 28)).run()
    _assert_clean(test)
    assert owner.current(view.token) is None
    assert "financial_token" not in test.session_state
    assert not test.metric and not test.get("download_button")
    assert any("选择" in element.value or "撤下" in element.value for element in test.info)
