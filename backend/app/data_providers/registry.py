'Provider registry.'
from __future__ import annotations

_DEFAULT_PROVIDER = "biying"


def get_provider(name: str = _DEFAULT_PROVIDER):
    key = (name or _DEFAULT_PROVIDER).lower()
    if key == "biying":
        from app.data_providers.biying_provider import BiyingProvider

        return BiyingProvider()
    if key == "akshare":
        from app.data_providers.akshare_provider import AkshareProvider

        return AkshareProvider()
    raise ValueError(f"Unsupported data provider: {name}")
