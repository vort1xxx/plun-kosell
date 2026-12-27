"""Require core support rather than intercepting logs at runtime."""
def supported():
    from plbot import playerokbot
    return getattr(playerokbot, 'KOSELL_CHAT_REDACTION', False) is True
