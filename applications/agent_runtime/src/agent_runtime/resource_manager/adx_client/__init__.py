"""ADX resource provider. Imported only when deploy_mode=adx."""

from .config import AdxVolumeMapping, parse_volume_map
from .provider import AdxPodClient

__all__ = ["AdxPodClient", "AdxVolumeMapping", "parse_volume_map"]
