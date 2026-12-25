"""An implicit check becomes one check per column of its type."""

from unittest.mock import patch

import pytest

from streamdaq.checks import InRange, InRowComparison, Length, WindowDataQualityCheck
from streamdaq.checks.implicit import expand_implicit_checks
from streamdaq.measures import Max, Mean, MeanLength, MissingCount, Percentiles, RegexCount

_TYPES = {"ts": int, "temp": float, "count": int, "plant": str, "on": bool, "data": dict}


def _expand(*checks, types=_TYPES, excluded=("ts",)):
    return expand_implicit_checks(list(checks), types, set(excluded))


def _columns(measure, types) -> list[str]:
    checks = _expand(WindowDataQualityCheck("c", measure), types=types)
    return [check.measure.column for check in checks]


class TestExpansion:
    def test_an_instant_check_is_copied_for_each_column(self):
        assert _expand(InRange("ok", "@numeric", 0, 9)) == [
            InRange("ok_temp", "temp", 0, 9),
            InRange("ok_count", "count", 0, 9),
        ]

    def test_a_window_check_is_copied_with_its_measure_and_must_be(self):
        checks = _expand(WindowDataQualityCheck("mean", Mean("@numeric", precision=1), ">= 5"))
        assert [(check.name, check.measure) for check in checks] == [
            ("mean_temp", Mean("temp", precision=1)),
            ("mean_count", Mean("count", precision=1)),
        ]
        assert [checks[0].must_be(value) for value in (4, 5)] == [False, True]

    def test_categorical_matches_only_text(self):
        assert _columns(MeanLength("@categorical"), _TYPES) == ["plant"]

    def test_explicit_checks_are_kept_as_they_are_and_in_order(self):
        first = Length("len", "plant", ">0")
        last = InRowComparison("cmp", ["temp", "count"], "gt")
        checks = _expand(first, InRange("ok", "@numeric", 0, 9), last)
        assert checks[0] is first and checks[-1] is last
        assert len(checks) == 4

    def test_excluded_columns_never_match(self):
        checks = _expand(InRange("ok", "@numeric", 0, 9), excluded=("ts", "count", None))
        assert [check.column for check in checks] == ["temp"]

    def test_a_measure_that_does_not_apply_to_the_type_matches_nothing(self):
        assert _columns(Mean("@categorical"), _TYPES) == []

    def test_no_matching_column_is_logged_and_the_check_is_left_out(self):
        with patch("streamdaq.checks.implicit.logger") as logger:
            assert _expand(InRange("ok", "@numeric", 0, 9), types={"plant": str}) == []
        logger.warning.assert_called_once()

    def test_a_name_already_in_use_is_rejected(self):
        with pytest.raises(ValueError, match="already in use.*ok_temp"):
            _expand(InRange("ok", "@numeric", 0, 9), InRange("ok_temp", "count", 0, 9))


class TestColumnsThatCanBeNull:
    @pytest.mark.parametrize("measure", [MissingCount("@numeric"), Max("@numeric")])
    def test_a_measure_that_supports_null_matches_them(self, measure):
        assert _columns(measure, {"a": float | None, "b": int}) == ["a", "b"]

    @pytest.mark.parametrize(
        "measure",
        [Mean("@numeric"), Percentiles("@numeric")],  # one by the numeric rule, one listed
    )
    def test_a_measure_that_fails_on_null_skips_them_with_a_warning(self, measure):
        with patch("streamdaq.checks.implicit.logger") as logger:
            assert _columns(measure, {"a": float | None, "b": int}) == ["b"]
        logger.warning.assert_called_once()

    def test_the_type_is_still_checked(self):
        types = {"a": str | None, "b": float | None}
        assert _columns(MeanLength("@categorical"), types) == ["a"]
        assert _columns(RegexCount("@categorical", ".*"), types) == []
