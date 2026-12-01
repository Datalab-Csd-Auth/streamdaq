from streamdaq.schema.policies import SCHEMA_POLICY_REGISTRY, SchemaPolicy


def schema_policy(name: str | None = None):
    """Registers the decorated function as a custom schema evolution policy.

    The function gets a ``Violation`` and a read-only ``ContractView`` of the task's contract,
    and returns ``True`` to evolve, ``False`` to keep the violation pending, or ``None`` for no
    opinion.
    """

    def decorator(func: SchemaPolicy) -> SchemaPolicy:
        SCHEMA_POLICY_REGISTRY[name or func.__name__] = func
        return func

    return decorator
