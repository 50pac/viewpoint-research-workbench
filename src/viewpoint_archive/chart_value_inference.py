"""Bind workflow sources before applying the frozen chart readout formulas.

The v1 formula module retains its exact bytes: historical cards store its
rules hash, so adding an input adapter must not invalidate old calculations.
"""
from __future__ import annotations

from ._chart_value_inference_v1 import build_chart_value_readouts as _build_v1
from .financial_report_bindings import bind_financial_reports


def build_chart_value_readouts(financial_bundle, documents=None):
    bound, _ = bind_financial_reports(financial_bundle, documents)
    return _build_v1(bound, documents)
