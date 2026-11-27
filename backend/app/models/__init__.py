"""Extra database models.

Every module in this package is imported by :func:`load_all` before ``Base.metadata.create_all``
runs, so a feature can add tables by dropping one file here that defines SQLAlchemy models on
:class:`app.db.Base`. Nothing else needs wiring.
"""

from __future__ import annotations

import importlib
import logging
import pkgutil

log = logging.getLogger("folio")


def load_all() -> list[str]:
    loaded: list[str] = []
    for mod_info in pkgutil.iter_modules(__path__):
        if mod_info.name.startswith("_"):
            continue
        try:
            importlib.import_module(f"{__name__}.{mod_info.name}")
            loaded.append(mod_info.name)
        except Exception as e:  # noqa: BLE001 - one broken model module must not take the API down
            log.warning("Model module %s failed to import and was skipped: %s", mod_info.name, e)
    return loaded
