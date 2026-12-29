"""A platform that only makes the address setting visible to Hermes. It sends nothing."""
from . import settings


def _cryptography_present():
    try:
        import cryptography  # noqa: F401
        return True
    except ImportError:
        return False


def _build(config):
    from gateway.config import Platform
    from gateway.platforms.base import BasePlatformAdapter, SendResult

    class HermeneusAdapter(BasePlatformAdapter):
        async def connect(self, *, is_reconnect=False):
            return bool(settings.address())

        async def disconnect(self):
            return None

        async def send(self, chat_id, content, reply_to=None, metadata=None):
            return SendResult(success=False, error="Hermeneus only sends phone alerts about your "
                                                   "chats. Messages cannot be sent through it.")

        async def get_chat_info(self, chat_id):
            return {"name": "Hermeneus", "type": "dm"}

    return HermeneusAdapter(config, Platform("hermeneus"))


def _enablement():
    address = settings.address()
    return {"relay_url": address} if address else None


def register(ctx):
    ctx.register_platform(
        name="hermeneus", label="Hermeneus", adapter_factory=_build,
        check_fn=_cryptography_present, is_connected=lambda config: bool(settings.address()),
        required_env=[settings.NAME], install_hint="Install the Python package cryptography.",
        env_enablement_fn=_enablement, emoji="🔔", pii_safe=True)
