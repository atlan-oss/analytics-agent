"""A PBIR projection renamed on the visual (`nativeQueryRef`) is recorded by the model's own
field name, which is the name a table or measure actually carries."""
from __future__ import annotations

import plain_pytest as pytest

from metrics_agent.plugs.readers.powerbi import _pbir_projections


def _vis(field: dict, native: str) -> dict:
    return {"query": {"queryState": {"Category": {"projections": [
        {"field": field, "queryRef": "x", "nativeQueryRef": native}]}}}}


def test_a_renamed_column_keeps_its_model_name():
    field = {"Column": {"Expression": {"SourceRef": {"Entity": "DIM_GEO"}},
                        "Property": "GEO_CODE"}}
    assert _pbir_projections(_vis(field, "Region")) == ([], ["GEO_CODE"])


def test_a_renamed_measure_keeps_its_model_name():
    field = {"Measure": {"Expression": {"SourceRef": {"Entity": "FACT"}},
                         "Property": "Total Sales"}}
    assert _pbir_projections(_vis(field, "Sales (USD)")) == (["Total Sales"], [])


def test_the_label_is_the_fallback_when_the_field_names_nothing():
    assert _pbir_projections(_vis({}, "Region")) == ([], ["Region"])


Tests = pytest.cases(globals())
