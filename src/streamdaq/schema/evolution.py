import dataclasses
from collections.abc import Iterable
from typing import Any

from streamdaq.schema.base import SchemaContract, SchemaField
from streamdaq.schema.check import Evolve, SchemaCheck
from streamdaq.schema.utils import merge_types


def _used_columns(column_users: Iterable[Any]) -> set[str]:
    """The columns these dataclasses name in a `column`, `*_column` or `columns` attribute."""
    columns = set()
    for user in column_users:
        for field in dataclasses.fields(user):
            if field.name == "column" or field.name.endswith("_column"):
                columns.add(getattr(user, field.name))
        columns.update(getattr(user, "columns", []))
    return columns


class Evolver:
    """Counts the evolvable violations, and decides with the SchemaCheck's policies when the
    contract evolves. Pure Python: it never sees Pathway.

    It decides once: after its first evolution the task is replaced by one on the new contract.
    """

    def __init__(
        self,
        schema_check: SchemaCheck,
        current_contract: SchemaContract,
        column_users: Iterable[Any] = (),
    ) -> None:
        self.schema_check = schema_check
        self.current_contract = current_contract
        self.protected_columns = _used_columns(column_users)
        # Keyed by (kind, field), e.g. ("unexpected", "sensor_h")
        self.violation_counts: dict[tuple[str, str], int] = {}
        self.observed_types: dict[tuple[str, str], str] = {}
        self.seen_null: set[tuple[str, str]] = set()
        # The worker is about to be replaced, so deciding again would only repeat it
        self.already_evolved = False

    def observe(
        self, record: dict[str, Any] | None, issues: list[dict[str, Any]]
    ) -> SchemaContract | None:
        """The next contract, if this record's violations got a change accepted; None otherwise."""
        if self.already_evolved:
            return None

        # Break a streak of missing violations: if a record has the field, it is no longer missing
        if record is not None:
            for field in record:
                self.violation_counts.pop(("missing", field), None)

        changes: dict[str, SchemaField | None] = {}
        for issue in issues:
            kind = issue["kind"]
            # Only `missing`, `unexpected` and `type_mismatch` can have one
            evolve = getattr(self.schema_check.on_violations, f"on_{kind}").evolve
            if evolve is None:
                continue
            key = (kind, issue["field"])
            self.violation_counts[key] = self.violation_counts.get(key, 0) + 1
            self._remember_type(key, issue)
            if self.violation_counts[key] >= evolve.after_n:
                change = self._propose_change(key)
                if self._is_allowed(key, change, evolve):
                    changes[issue["field"]] = change

        if not changes:
            return None
        self.already_evolved = True
        return self.current_contract.evolve(changes)

    def _remember_type(self, key: tuple[str, str], issue: dict[str, Any]) -> None:
        value_type = issue.get("got")
        if value_type is None:  # A missing field has no type
            return
        if value_type == "null":
            self.seen_null.add(key)
        else:
            self.observed_types[key] = merge_types(
                self.observed_types.get(key, value_type), value_type
            )

    def _is_allowed(self, key: tuple[str, str], change: SchemaField | None, evolve: Evolve) -> bool:
        kind, field = key
        expected = self.current_contract.fields[field].type if kind != "unexpected" else None
        observed = self.observed_types.get(key, "null") if kind != "missing" else None

        # Guard first, no policy can override it: the checks can't use a dropped or a json column
        if field in self.protected_columns and (change is None or change.type == "json"):
            return False
        return any(policy.matches(field, expected, observed) for policy in evolve.policies)

    def _propose_change(self, key: tuple[str, str]) -> SchemaField | None:
        kind, field = key
        if kind == "missing":
            return None
        if kind == "unexpected":
            # Seen only as null, its type is unknown, so it takes any JSON
            return SchemaField(
                type=self.observed_types.get(key, "json"),
                required=False,
                nullable=key in self.seen_null,
            )
        # Merged with the old type, so the records that matched it still conform
        old = self.current_contract.fields[field]
        return old.model_copy(update={"type": merge_types(old.type, self.observed_types[key])})
