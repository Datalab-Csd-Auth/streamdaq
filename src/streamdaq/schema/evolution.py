import re
from fnmatch import fnmatchcase
from types import MappingProxyType
from typing import Any, Literal

from streamdaq.schema.config import TYPE_GROUPS, EvolutionConfig, PolicyRule
from streamdaq.schema.contract import SchemaContract, ViolationCounter, merge_types
from streamdaq.schema.policies import SCHEMA_POLICY_REGISTRY, ContractView, Violation
from streamdaq.storage.namespace_store import NamespaceStore

Decision = dict[str, Any] | Literal["deny", "pending"] | None


def count_violations(
    store: NamespaceStore[ViolationCounter],
    task_name: str,
    contract_version: int,
    messages: list[dict[str, Any]],
) -> None:
    """Adds the violations a worker sent to the task's counters. Older versions are ignored."""
    counters: dict[str, ViolationCounter] = {}
    for message in messages:
        if message["version"] != contract_version:
            continue
        key = f"{task_name}:{message['kind']}:{message['field']}"
        counter = counters.get(key) or store.get(key)
        if counter is not None and counter.version != contract_version:
            counter = None
        if message.get("reset"):
            # a record that has the field again ends a "missing" streak
            if counter is not None:
                counter.count = 0
                counters[key] = counter
            continue
        if counter is None:
            counter = ViolationCounter(
                task=task_name,
                version=contract_version,
                kind=message["kind"],
                field=message["field"],
                first_seen=message["event_time"],
                last_seen=message["event_time"],
            )
        counter.count += 1
        counter.last_seen = message["event_time"]
        if message["observed"] is not None and message["observed"] not in counter.observed:
            counter.observed.append(message["observed"])
        counters[key] = counter
    for key, counter in counters.items():
        store[key] = counter


def decide(
    counter: ViolationCounter,
    contract: SchemaContract,
    evolution: EvolutionConfig,
    protected: set[str],
) -> Decision:
    """The evolution decision for a counter that reached ``after_n``.

    Returns the contract change to apply, "deny", "pending" (a custom policy said False), or
    None when a guard stopped it or no rule matched.
    """
    kind, name = counter.kind, counter.field
    expected = contract.fields[name].type if name in contract.fields else None
    observed = None if kind == "missing" else _observed_type(counter.observed)

    # Guards, which policies can't override
    if name in protected:
        if kind == "missing":
            return None
        if kind == "type_mismatch" and (expected, observed) != ("int", "float"):
            return None

    violation = Violation(
        kind=kind,
        field=name,
        expected_type=expected,
        observed_type=observed,
        count=counter.count,
        first_seen=counter.first_seen,
        last_seen=counter.last_seen,
    )
    for rule in evolution.policies:
        if not _matches(rule, violation):
            continue
        if rule.action == "evolve":
            return _change(counter, observed)
        if rule.action == "deny":
            return "deny"
        if counter.pending_at == counter.count:
            # already asked at this count; ask again only when the counter has grown
            return "pending"
        answer = SCHEMA_POLICY_REGISTRY[rule.custom](violation, _view(contract))
        if answer is True:
            return _change(counter, observed)
        if answer is False:
            return "pending"
    return None


def _observed_type(observed: list[str]) -> str:
    types = [observed_type for observed_type in observed if observed_type != "null"]
    return merge_types(types) if types else "null"


def _change(counter: ViolationCounter, observed: str | None) -> dict[str, Any]:
    change: dict[str, Any] = {"kind": counter.kind, "field": counter.field}
    if counter.kind == "unexpected":
        change.update(
            type="json" if observed == "null" else observed, nullable="null" in counter.observed
        )
    elif counter.kind == "type_mismatch":
        change["type"] = observed
    return change


def _types(types_or_groups: list[str]) -> set[str]:
    types = set()
    for type_or_group in types_or_groups:
        types.update(TYPE_GROUPS.get(type_or_group, (type_or_group,)))
    return types


def _matches(rule: PolicyRule, violation: Violation) -> bool:
    if rule.name is not None:
        patterns = [rule.name] if isinstance(rule.name, str) else rule.name
        if not any(fnmatchcase(violation.field, pattern) for pattern in patterns):
            return False
    if rule.name_regex is not None and not re.fullmatch(rule.name_regex, violation.field):
        return False
    if rule.expected is not None and violation.expected_type not in _types(rule.expected):
        return False
    if rule.observed is not None and violation.observed_type not in _types(rule.observed):
        return False
    return True


def _view(contract: SchemaContract) -> ContractView:
    snapshot = contract.model_copy(deep=True)
    return ContractView(version=snapshot.version, fields=MappingProxyType(snapshot.fields))
