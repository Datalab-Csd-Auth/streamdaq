"""`SchemaCheck` holds the alert settings per violation kind and rejects unknown keys."""

import pytest
from pydantic import ValidationError

from streamdaq.schema.check import Alert, EverySeconds, Evolve, EvolvePolicy, SchemaCheck


def test_the_defaults_alert_every_violation():
    check = SchemaCheck()
    assert check.include_raw is False
    for _, on_violation in check.on_violations:
        assert on_violation.alert == Alert(how_many=0, reset="on_evolution")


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
        {"on_violations": {"on_missing": {"alert": {"reset": "on_restart"}}}},
        {"on_violations": {"on_missing": {"alert": {"reset": {"every_seconds": 0}}}}},
        {"on_violations": {"on_missing": {"alert": True}}},
    ],
)
def test_an_invalid_setting_is_rejected(params):
    with pytest.raises(ValidationError):
        SchemaCheck(**params)


def _evolving(kind: str, **policy) -> SchemaCheck:
    evolve = {"after_n": 1, "policies": [policy]}
    return SchemaCheck(on_violations={f"on_{kind}": {"evolve": evolve}})


class TestEvolveSettings:
    def test_a_check_evolves_only_if_a_kind_does(self):
        assert SchemaCheck().evolves() is False
        assert _evolving("missing").evolves() is True

    @pytest.mark.parametrize("kind", ["null_not_allowed", "malformed", "not_an_object"])
    def test_a_kind_without_a_field_to_change_cannot_evolve(self, kind):
        with pytest.raises(ValidationError, match="can't evolve the schema"):
            _evolving(kind)

    @pytest.mark.parametrize(
        "kind, condition", [("missing", "observed"), ("unexpected", "expected")]
    )
    def test_a_condition_that_could_never_apply_is_rejected(self, kind, condition):
        with pytest.raises(ValidationError, match=f"can't have '{condition}'"):
            _evolving(kind, **{condition: ["int"]})

    @pytest.mark.parametrize(
        "policy, message",
        [
            ({"field": "("}, "invalid regex"),
            ({"observed": ["integer"]}, "unknown types"),
            ({"custom": "mine"}, "Extra inputs"),
        ],
    )
    def test_an_invalid_policy_is_rejected(self, policy, message):
        with pytest.raises(ValidationError, match=message):
            EvolvePolicy(**policy)

    @pytest.mark.parametrize("evolve", [{"after_n": 0, "policies": [{}]}, {"after_n": 1}])
    def test_evolve_needs_a_positive_count_and_policies(self, evolve):
        with pytest.raises(ValidationError):
            Evolve(**evolve)

    def test_evolve_needs_at_least_one_policy(self):
        with pytest.raises(ValidationError):
            Evolve(after_n=1, policies=[])


class TestEvolvePolicyMatches:
    @pytest.mark.parametrize(
        "policy, matches",
        [
            ({}, True),
            ({"field": "sensor_.*"}, True),
            ({"field": "sensor"}, False),  # the whole name must match
            ({"expected": ["int"]}, True),
            ({"expected": ["str", "int"]}, True),
            ({"expected": ["str"]}, False),
            ({"observed": ["numeric"]}, True),
            ({"observed": ["scalar"]}, True),
            ({"observed": ["any"]}, True),
            ({"observed": ["json"]}, False),
            ({"field": "sensor_.*", "observed": ["str"]}, False),  # every condition must match
        ],
    )
    def test_conditions(self, policy, matches):
        assert EvolvePolicy(**policy).matches("sensor_h", "int", "float") is matches

    def test_null_is_in_any_but_not_in_scalar(self):
        assert EvolvePolicy(observed=["any"]).matches("a", None, "null") is True
        assert EvolvePolicy(observed=["scalar"]).matches("a", None, "null") is False
