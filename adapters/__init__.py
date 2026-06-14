"""Adapter registry — maps adapter name (from config.yaml) to adapter class."""

from .base import BaseAdapter, AppDiscovery, OperationSpec, SequenceSpec, LoadProfileSpec, DataLoaderSpec
from .specjenterprise import SPECjEnterpriseAdapter

REGISTRY: dict[str, type] = {
    "specjenterprise": SPECjEnterpriseAdapter,
}


def get_adapter(name: str, config: dict) -> BaseAdapter:
    cls = REGISTRY.get(name)
    if cls is None:
        raise ValueError(
            f"Unknown adapter '{name}'. Available: {list(REGISTRY.keys())}. "
            "Add a new adapter class in adapters/ and register it here."
        )
    return cls(config)
