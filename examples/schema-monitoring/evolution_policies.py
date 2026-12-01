"""A custom schema policy, loaded with `streamdaq serve --files evolution_policies.py`."""

from streamdaq.custom import schema_policy


@schema_policy("numeric_fields_only")
def numeric_fields_only(violation, contract):
    """Evolves new numeric fields; any other new field stays an alert."""
    return violation.observed_type in ("int", "float")
