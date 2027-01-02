"""Encrypted phone alerts for a Hermes server."""

VERSION = "1.2.1"


def reset_for_tests():
    """Drop process-wide caches and stop any sender."""
    from . import cards, chats, sender, settings
    cards.reset()
    sender.close_all(timeout=0.5)
    chats.reset()
    settings.reset()
