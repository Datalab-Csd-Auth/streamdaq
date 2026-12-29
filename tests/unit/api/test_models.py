import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from streamdaq.api.engine import build_task
from streamdaq.api.models import (
    InactivityDetectionParams,
    InputConfig,
    InstantCheckConfig,
    MeasureConfig,
    OutputConfig,
    TaskConfig,
    WindowCheckConfig,
    WindowChecksConfig,
    WindowConfig,
)
from streamdaq.custom import assessment
from streamdaq.schema import SchemaCheck


def test_measure_config_valid():
    config = MeasureConfig(type="Mean", params={"column": "temperature"})
    assert config.type == "Mean"
    assert config.params["column"] == "temperature"


def test_measure_config_invalid_type():
    with pytest.raises(HTTPException) as exc_info:
        MeasureConfig(type="NonExistentType", params={})
    assert exc_info.value.status_code == 400


def test_measure_config_invalid_params():
    with pytest.raises(HTTPException) as exc_info:
        # InRangeCount requires low and high, passing something wrong
        MeasureConfig(type="InRangeCount", params={"column": "age", "low": "not_a_number"})
    assert exc_info.value.status_code == 400
    assert "Invalid params for InRangeCount" in exc_info.value.detail


def test_instant_check_config_valid():
    config = InstantCheckConfig(
        name="Valid Age", check_class="InRange", params={"column": "age", "low": 0, "high": 120}
    )
    assert config.name == "Valid Age"
    assert config.check_class == "InRange"
    assert config.params["column"] == "age"
    assert config.params["low"] == 0
    assert config.params["high"] == 120


def test_instant_check_config_invalid_check_class():
    with pytest.raises(HTTPException) as exc_info:
        InstantCheckConfig(name="Bad Check", check_class="NonExistent", params={})
    assert exc_info.value.status_code == 400


def test_instant_check_config_invalid_params():
    with pytest.raises(HTTPException) as exc_info:
        InstantCheckConfig(
            name="Bad Params",
            check_class="InRange",
            params={"column": "age"},  # Missing low and high
        )
    assert exc_info.value.status_code == 400
    assert "Invalid params for InRange" in exc_info.value.detail


def _mean_measure() -> MeasureConfig:
    return MeasureConfig(type="Mean", params={"column": "value"})


class TestWindowCheckConfigMustBe:
    """``WindowCheckConfig`` validates ``must_be`` through the resolver without mutating it."""

    def test_none_is_allowed(self):
        config = WindowCheckConfig(name="w", measure=_mean_measure(), must_be=None)
        assert config.must_be is None

    @pytest.mark.parametrize("expr", [">= 2", "[1, 5]"])
    def test_valid_grammar_is_accepted_and_kept_verbatim(self, expr):
        config = WindowCheckConfig(name="w", measure=_mean_measure(), must_be=expr)
        assert config.must_be == expr

    def test_registered_name_is_accepted_and_kept_verbatim(self):
        @assessment(name="IsDropSpike")
        def _is_drop_spike(reading):
            return reading >= 2.0

        config = WindowCheckConfig(name="w", measure=_mean_measure(), must_be="IsDropSpike")

        assert config.must_be == "IsDropSpike"

    def test_unknown_name_raises_http_400_mentioning_both_paths(self):
        with pytest.raises(HTTPException) as exc_info:
            WindowCheckConfig(name="w", measure=_mean_measure(), must_be="unknown")

        assert exc_info.value.status_code == 400
        assert "registered assessment" in exc_info.value.detail
        assert "comparison/range expression" in exc_info.value.detail


class TestInstantCheckConfigMustBe:
    """A bad ``must_be`` inside instant-check params surfaces as HTTP 400."""

    @pytest.mark.parametrize("check_class", ["Value", "Length"])
    def test_unknown_must_be_raises_http_400(self, check_class):
        with pytest.raises(HTTPException) as exc_info:
            InstantCheckConfig(
                name="v",
                check_class=check_class,
                params={"column": "value", "must_be": "unknown"},
            )

        assert exc_info.value.status_code == 400

    @pytest.mark.parametrize("check_class", ["Value", "Length"])
    def test_valid_grammar_must_be_is_accepted(self, check_class):
        config = InstantCheckConfig(
            name="v",
            check_class=check_class,
            params={"column": "value", "must_be": ">= 2"},
        )

        assert config.params["must_be"] == ">= 2"


def _window_check() -> WindowCheckConfig:
    return WindowCheckConfig(
        name="w",
        measure=MeasureConfig(type="Mean", params={"column": "a"}),
        must_be="[0, 1]",
    )


def _window_checks_config(*checks) -> WindowChecksConfig:
    return WindowChecksConfig(
        window=WindowConfig(type="tumbling", params={"duration": 5}),
        checks=list(checks),
        windowby_column="ts",
    )


class TestWindowChecksConfig:
    def test_missing_windowby_column_is_rejected(self):
        with pytest.raises(ValidationError, match="windowby_column"):
            WindowChecksConfig(
                window=WindowConfig(type="tumbling", params={"duration": 5}),
                checks=[_window_check()],
            )

    def test_optional_fields_default(self):
        config = _window_checks_config(_window_check())
        assert config.groupby_column is None
        assert config.include_window_bounds is True


def _instant_check() -> InstantCheckConfig:
    return InstantCheckConfig(
        name="r", check_class="InRange", params={"column": "a", "low": 0, "high": 1}
    )


class TestTaskConfigStartabilityValidation:
    """``TaskConfig`` validates startability at construction with rich 422 messages.

    Valid shapes: instant-only (no window checks config), window-only (window checks config), or
    both. The windowby column lives inside ``window_checks_config``, so the coupling between
    windowby and window checks is structural and needs no cross-field runtime validation.
    """

    def _config_kwargs(self, **overrides) -> dict:
        base = dict(
            name="t",
            input=InputConfig(type="jsonlines", params={"path": "/tmp/x.jsonl"}),
            output=OutputConfig(type="jsonlines", params={"filename": "o.jsonl"}),
            instant_checks=[_instant_check()],
            window_checks_config=_window_checks_config(_window_check()),
        )
        base.update(overrides)
        return base

    def test_both_instant_and_window_is_accepted(self):
        config = TaskConfig(**self._config_kwargs())
        assert config.name == "t"

    def test_instant_only_task_is_accepted(self):
        config = TaskConfig(**self._config_kwargs(window_checks_config=None))
        assert config.instant_checks and config.window_checks_config is None

    def test_window_only_task_is_accepted(self):
        config = TaskConfig(**self._config_kwargs(instant_checks=[]))
        assert config.instant_checks == []

    def test_wait_for_late_defaults_to_none(self):
        config = TaskConfig(**self._config_kwargs())
        assert config.wait_for_late is None

    def test_wait_for_late_accepts_a_value(self):
        config = TaskConfig(**self._config_kwargs(wait_for_late=5))
        assert config.wait_for_late == 5

    def test_append_only_input_defaults_to_true(self):
        config = TaskConfig(**self._config_kwargs())
        assert config.task_kwargs["append_only_input"] is True

    def test_append_only_input_can_be_disabled(self):
        config = TaskConfig(**self._config_kwargs(append_only_input=False))
        assert config.task_kwargs["append_only_input"] is False

    @pytest.mark.parametrize(
        "override, expected_error",
        [
            (dict(input=None), "Input configuration is required."),
            (dict(output=None), "Output configuration is required."),
        ],
    )
    def test_missing_input_or_output_reported(self, override, expected_error):
        with pytest.raises(HTTPException) as exc_info:
            TaskConfig(**self._config_kwargs(**override))
        assert exc_info.value.status_code == 422
        assert expected_error in exc_info.value.detail

    def test_no_checks_at_all_is_rejected(self):
        with pytest.raises(HTTPException) as exc_info:
            TaskConfig(
                **self._config_kwargs(
                    instant_checks=[],
                    window_checks_config=None,
                )
            )
        assert exc_info.value.status_code == 422
        assert (
            "At least one instant check, window check or schema check is required."
            in exc_info.value.detail
        )

    def test_window_config_with_empty_checks_counts_as_no_checks(self):
        with pytest.raises(HTTPException) as exc_info:
            TaskConfig(
                **self._config_kwargs(
                    instant_checks=[],
                    window_checks_config=_window_checks_config(),
                )
            )
        assert exc_info.value.status_code == 422
        assert (
            "At least one instant check, window check or schema check is required."
            in exc_info.value.detail
        )


class TestTaskConfigSchemaCheck:
    def _config_kwargs(self, **overrides) -> dict:
        schema = {"t": {"type": "float", "required": True, "nullable": False}}
        base = dict(
            name="t",
            input=InputConfig(type="jsonlines", params={"path": "/tmp/x.jsonl", "schema": schema}),
            output=OutputConfig(type="jsonlines", params={"filename": "o.jsonl"}),
        )
        base.update(overrides)
        return base

    def test_a_schema_check_alone_is_a_valid_task(self):
        config = TaskConfig(**self._config_kwargs(schema_check={}))
        assert config.schema_check == SchemaCheck()

    def test_it_reaches_the_task(self):
        config = TaskConfig(
            **self._config_kwargs(
                schema_check={"on_violations": {"on_missing": {"alert": {"how_many": 3}}}}
            )
        )
        task = build_task(config)
        assert task.schema_check.on_violations.on_missing.alert.how_many == 3

    def test_an_unknown_key_is_rejected(self):
        with pytest.raises(ValidationError):
            TaskConfig(**self._config_kwargs(schema_check={"on_violatons": {}}))


class TestInactivityDetectionParams:
    def test_seconds_fields_stay_plain_numbers(self):
        params = InactivityDetectionParams(allowed_inactivity_period_sec=5, refresh_rate_sec=2)
        assert params.allowed_inactivity_period_sec == 5
        assert params.refresh_rate_sec == 2

    def test_model_dump_is_expected_fields(self):
        params = InactivityDetectionParams(allowed_inactivity_period_sec=5)
        assert params.model_dump() == {
            "allowed_inactivity_period_sec": 5,
            "refresh_rate_sec": 1,
            "groupby_column": None,
        }

    def test_refresh_rate_defaults_to_one(self):
        assert InactivityDetectionParams(allowed_inactivity_period_sec=5).refresh_rate_sec == 1

    def test_groupby_column_defaults_to_none(self):
        assert InactivityDetectionParams(allowed_inactivity_period_sec=5).groupby_column is None

    @pytest.mark.parametrize(
        "params",
        [
            {"allowed_inactivity_period_sec": 0},
            {"allowed_inactivity_period_sec": -5},
            {"allowed_inactivity_period_sec": 5, "refresh_rate_sec": 0},
            {"allowed_inactivity_period_sec": 5, "refresh_rate_sec": -1},
        ],
    )
    def test_non_positive_periods_are_rejected(self, params):
        with pytest.raises(ValidationError):
            InactivityDetectionParams(**params)


class TestTaskConfigInactivityDetection:
    def test_accepts_inactivity_params(self):
        config = TaskConfig(
            name="t",
            input=InputConfig(type="jsonlines", params={"path": "/tmp/x.jsonl"}),
            output=OutputConfig(type="jsonlines", params={"filename": "o.jsonl"}),
            instant_checks=[
                InstantCheckConfig(
                    name="r", check_class="InRange", params={"column": "a", "low": 0, "high": 1}
                )
            ],
            inactivity_detection_params={"allowed_inactivity_period_sec": 5},
        )
        assert isinstance(config.inactivity_detection_params, InactivityDetectionParams)
        assert config.inactivity_detection_params.allowed_inactivity_period_sec == 5
