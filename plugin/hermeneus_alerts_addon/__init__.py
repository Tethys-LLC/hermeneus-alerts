"""Encrypted phone alerts for a Hermes server."""

VERSION = "1.1.0"


def reset_for_tests():
    """Drop process-wide caches and stop any sender."""
    from . import chats, sender, settings
    sender.close_all(timeout=0.5)
    chats.reset()
    settings.reset()
