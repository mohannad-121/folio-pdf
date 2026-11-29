"""Cloud storage providers used by :mod:`app.tools.connectors`."""

from __future__ import annotations

from .base import Provider
from .box import Box
from .dropbox import Dropbox
from .google import GoogleDrive
from .onedrive import OneDrive

#: Provider id -> instance, in display order.
PROVIDERS: dict[str, Provider] = {p.id: p for p in (GoogleDrive(), Dropbox(), OneDrive(), Box())}

__all__ = ["PROVIDERS", "Provider"]
