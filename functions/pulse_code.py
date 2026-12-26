"""The 6 digits an authenticator app shows, for Pulse's sign-in.

The app and the server hold the same key (PULSE_CODE_KEY), and each works the
digits out from it and the time: the public standard (TOTP, RFC 6238) as every
app does it, SHA-1 and a new code every 30 seconds. Nothing is ever asked of
the phone or of a service.
"""

import base64
import hashlib
import hmac

SECONDS = 30
KEY_BYTES = 16          # the standard's least. A shorter one could be guessed from a few codes


def read_key(text):
    """The key as an app takes it (base32, spaces allowed), or None if it isn't one."""
    text = ''.join(str(text or '').split()).upper().rstrip('=')
    try:
        key = base64.b32decode(text + '=' * (-len(text) % 8))
    except ValueError:
        return None
    return key if len(key) >= KEY_BYTES else None


def code_for(key, step):
    """The code of one half minute: `step` is how many there were since 1970."""
    digest = hmac.new(key, step.to_bytes(8, 'big'), hashlib.sha1).digest()
    at = digest[-1] & 15
    return f"{(int.from_bytes(digest[at:at + 4], 'big') & 0x7fffffff) % 1_000_000:06}"


def step_of(key, code, seconds):
    """Which half minute a typed code is for, or None if it's wrong. The one
    before and the one after count too: typing takes a moment, and a phone's
    clock can be a little off."""
    typed = ''.join(str(code or '').split()).encode()
    now, found = int(seconds) // SECONDS, None
    for step in (now - 1, now, now + 1):
        if hmac.compare_digest(code_for(key, step).encode(), typed):
            found = step
    return found
