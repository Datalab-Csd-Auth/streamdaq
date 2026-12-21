"""`SchemaCheck` holds the alert settings per violation kind and rejects unknown keys."""

import pytest
from pydantic import ValidationError

from streamdaq.schema.check import Alert, EverySeconds, SchemaCheck


def test_the_defaults_alert_every_violation():
    check = SchemaCheck()
    assert check.include_raw is False
    for _, on_violation in check.on_violations:
        assert on_violation.alert == Alert(how_many=0, reset="never")


def test_settings_are_read_per_kind():
    check = SchemaCheck(
        include_raw=True,
        on_violations={
            "on_malformed": {"alert": {"how_many": 50, "reset": {"every_seconds": 3600}}},
            "on_null_not_allowed": {"alert": False},
        },
    )
    assert check.include_raw is True
    assert check.on_violations.on_malformed.alert == Alert(
        how_many=50, reset=EverySeconds(every_seconds=3600)
    )
    assert check.on_violations.on_null_not_allowed.alert is False
    # A kind that isn't listed keeps the defaults
    assert check.on_violations.on_missing.alert == Alert()


@pytest.mark.parametrize(
    "params",
    [
        {"on_violatons": {}},  # a misspelt setting
        {"on_violations": {"on_evb_structure": {}}},  # an unknown kind
        {"on_violations": {"on_missing": {"alert": {"how_many": -1}}}},
        {"on_violations": {"on_missing": {"alert": {"reset": "on_evolution"}}}},
        {"on_violations": {"on_missing": {"alert": {"reset": {"every_seconds": 0}}}}},
        {"on_violations": {"on_missing": {"alert": True}}},
    ],
)
def test_an_invalid_setting_is_rejected(params):
    with pytest.raises(ValidationError):
        SchemaCheck(**params)
