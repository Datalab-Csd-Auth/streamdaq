import dataclasses
from collections import Counter
from types import NoneType
from typing import Any, get_args

from streamdaq.checks.base import DataQualityCheck
from streamdaq.checks.instant import InRange, Value
from streamdaq.checks.window import WindowDataQualityCheck
from streamdaq.logging.utils import get_logger
from streamdaq.measures import (
    AboveMeanFraction,
    Monotonic,
    Ndarray,
    Percentiles,
    RegexCount,
    RegexFraction,
)
from streamdaq.measures.base import DataQualityMeasure
from streamdaq.utils.data_type_applicability import DataTypeApplicability

logger = get_logger(__name__)

# Given as a check's column, they stand for every column of that type
IMPLICIT_COLUMNS = {
    "@numeric": DataTypeApplicability.NUMERIC_ONLY,
    "@categorical": DataTypeApplicability.CATEGORICAL_ONLY,
}

# TODO: Find a better solution than a hand-kept list, e.g. make the checks ignore nulls.
# A null value makes these fail, which would stop the whole task. Every numeric-only measure
# fails too, but a rule covers those
_FAIL_ON_NULL = (
    InRange,
    Value,
    AboveMeanFraction,
    Monotonic,
    Ndarray,
    Percentiles,
    RegexCount,
    RegexFraction,
)


def expand_implicit_checks(
    checks: list[DataQualityCheck], column_types: dict[str, Any], excluded: set[str | None]
) -> list[DataQualityCheck]:
    """The checks, with each implicit one replaced by a check per matching column, named
    `{check}_{column}`. The `excluded` columns never match."""
    # The columns that may match, each with its type and whether it can be null
    candidates = {
        column: _split_optional(column_type)
        for column, column_type in column_types.items()
        if column not in excluded
    }

    expanded = []
    # The names given to the copies, to check at the end that none was already in use
    new_names = set()
    for check in checks:
        # An explicit check already names its column, so it's kept as it is
        if not _is_implicit(check):
            expanded.append(check)
            continue

        # An implicit check is replaced by one copy per matching column, e.g. "mean" on
        # "@numeric" becomes "mean_temp" and "mean_hum"
        columns = _matching_columns(check, candidates)
        copies = [_copy_for_column(check, column) for column in columns]
        expanded.extend(copies)
        new_names.update(copy.name for copy in copies)

    # Two checks with the same name would write to the same result column
    _reject_name_clashes(new_names, expanded)
    return expanded


def _column_owner(check: DataQualityCheck) -> DataQualityCheck | DataQualityMeasure:
    """What holds the check's column: a window check's is on its measure."""
    return check.measure if isinstance(check, WindowDataQualityCheck) else check


def _is_implicit(check: DataQualityCheck) -> bool:
    # Multi-column checks have no `column`
    return getattr(_column_owner(check), "column", None) in IMPLICIT_COLUMNS


def _split_optional(column_type: Any) -> tuple[Any, bool]:
    """The type without its `None`, and whether it had one: `float | None` is (float, True)."""
    options = get_args(column_type)
    if NoneType not in options:
        return column_type, False
    return next(option for option in options if option is not NoneType), True


def _matching_columns(
    check: DataQualityCheck, candidates: dict[str, tuple[Any, bool]]
) -> list[str]:
    """The columns an implicit check applies to; the ones it has to leave out are logged."""
    owner = _column_owner(check)
    wanted = IMPLICIT_COLUMNS[owner.column]
    fails_on_null = _fails_on_null(owner)

    matching = []
    for column, (column_type, can_be_null) in candidates.items():
        if not (wanted.is_applicable_to(column_type) and owner.is_applicable_to(column_type)):
            continue
        if can_be_null and fails_on_null:
            logger.warning(
                "Check '%s' skips column '%s': it can be null, which %s doesn't support.",
                check.name,
                column,
                type(owner).__name__,
            )
            continue
        matching.append(column)

    if not matching:
        # Not an error: the same task can run on data with or without such columns
        logger.warning("Check '%s' matches no %s column.", check.name, owner.column)
    return matching


def _fails_on_null(owner: DataQualityCheck | DataQualityMeasure) -> bool:
    is_numeric_only = owner._applicability is DataTypeApplicability.NUMERIC_ONLY
    return is_numeric_only or isinstance(owner, _FAIL_ON_NULL)


def _copy_for_column(check: DataQualityCheck, column: str) -> DataQualityCheck:
    """The explicit check that an implicit one stands for on this column."""
    name = f"{check.name}_{column}"
    if isinstance(check, WindowDataQualityCheck):
        measure = dataclasses.replace(check.measure, column=column)
        return dataclasses.replace(check, name=name, measure=measure)
    return dataclasses.replace(check, name=name, column=column)


def _reject_name_clashes(new_names: set[str], checks: list[DataQualityCheck]) -> None:
    counts = Counter(check.name for check in checks)
    clashes = sorted(name for name in new_names if counts[name] > 1)
    if clashes:
        raise ValueError(f"Implicit checks expand to names already in use: {clashes}.")
