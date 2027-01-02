"""Dashboard routes. Hermes mounts them behind its own sign-in."""
import os

from fastapi import APIRouter

from .. import VERSION, keys, settings
from . import cards, common, gitops, restart, usage


def build_router():
    router = APIRouter()

    @router.get("/capabilities")
    def capabilities():
        routes = sorted(f"{method} {route.path}" for route in router.routes for method in route.methods)
        return common.reply({"plugin_version": VERSION, "routes": routes})

    @router.get("/pairing")
    def pairing():
        address = settings.address()
        if not address:
            return common.reply({"detail": f"Set {settings.NAME} on this server first."}, 409)
        try:
            install_key, preview_key = keys.load()
        except keys.KeyProblem as error:
            # Not 409: the app reads that as "no address".
            return common.reply({"detail": str(error)}, 503 if isinstance(error, keys.LockBusy) else 500)
        return common.reply({
            "relay_url": address.rstrip("/"), "install_key": install_key,
            "preview_key": common.base64_text(preview_key), "platform": "hermeneus",
            "payload_version": 1, "plugin_version": VERSION})

    if os.name != "nt":
        restart.add(router)
    cards.add(router)
    gitops.add(router)
    usage.add(router)
    return router
