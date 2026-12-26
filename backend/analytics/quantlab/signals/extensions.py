"""Load research modules declared by enabled plugins (docs/plugins.md)."""

import importlib.util
import logging
from pathlib import Path
import sys

log = logging.getLogger(__name__)


def load(registry, specs):
    """Register each ``(plugin_id, path)``. A failing plugin leaves the core catalog intact."""
    from backend.analytics.quantlab import plugin_api

    for owner, path in specs:
        path = Path(path)
        name = "sr_extension_" + owner.replace(".", "_").replace("-", "_")
        try:
            spec = importlib.util.spec_from_file_location(
                name, path, submodule_search_locations=[str(path.parent)]
            )
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            spec.loader.exec_module(module)
            if hasattr(module, "PYTHON_API_VERSION"):
                plugin_api.require_version(module.PYTHON_API_VERSION)
            module.register(registry.scoped(owner))
        except Exception as error:  # A plugin must not take down public research.
            registry.remove(owner)
            for key in [
                k for k in sys.modules if k == name or k.startswith(name + ".")
            ]:
                del sys.modules[key]
            log.exception("Research extension %s failed to load", owner)
            registry.extensions.append(
                dict(id=owner, status="failed", error=type(error).__name__)
            )
        else:
            registry.extensions.append(dict(id=owner, status="loaded"))
    return registry
