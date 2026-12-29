"""Hermes imports this file on its own, outside the plugin package."""
import os
import sys

_PLUGIN = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PLUGIN not in sys.path:
    sys.path.append(_PLUGIN)

from hermeneus_alerts_addon.web import build_router  # noqa: E402

router = build_router()
