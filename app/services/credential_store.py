"""Remembered sign-in: one saved mailbox session, encrypted at rest.

The session's secrets (Google refresh token, Microsoft MSAL token cache) are
written to ``session.bin`` encrypted with a random key. That key lives in the
operating system keyring (Secret Service / KWallet, macOS Keychain, Windows
Credential Locker). If no keyring is available the key falls back to a
private ``session.key`` file next to it, which protects the tokens only as well
as the file permissions do; ``storage_description()`` reports which is in use.

``session.json`` holds only non-secret metadata (provider and account name) so
the login page can show "Continue as ..." without touching the keyring on the
Tk thread, where an unlock prompt could freeze the window.
"""
import json
import logging
import os
from pathlib import Path

from app.parser import parser
from app.services.journal import write_private_json

KEYRING_SERVICE = "EmailSiftingAgent"
KEYRING_USER = "session-key"
log = logging.getLogger(__name__)


def _directory():
    # Read through the module so tests that patch USER_OPTIONS_DIR apply here.
    return Path(parser.USER_OPTIONS_DIR)


def _paths():
    directory = _directory()
    return directory / "session.json", directory / "session.bin", directory / "session.key"


def _keyring():
    """Return a usable keyring module, or None when only the fail backend exists."""
    try:
        import keyring
        from keyring.backends import fail
        if isinstance(keyring.get_keyring(), fail.Keyring):
            return None
        return keyring
    except Exception:
        return None


def _write_private_bytes(path, data):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name(f".{path.name}.tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def _read_key():
    # A key file exists only when the last save could not use the keyring.
    key_file = _paths()[2]
    if key_file.exists():
        return key_file.read_bytes().strip()
    keyring = _keyring()
    if keyring is None:
        return None
    try:
        value = keyring.get_password(KEYRING_SERVICE, KEYRING_USER)
    except Exception as error:
        raise SavedLoginUnavailable(f"System keyring is unavailable: {error}") from error
    return value.encode("ascii") if value else None


def _create_key():
    from cryptography.fernet import Fernet
    key_file = _paths()[2]
    keyring = _keyring()
    if keyring is not None:
        try:
            value = keyring.get_password(KEYRING_SERVICE, KEYRING_USER)
            if not value:
                value = Fernet.generate_key().decode("ascii")
                keyring.set_password(KEYRING_SERVICE, KEYRING_USER, value)
            key_file.unlink(missing_ok=True)
            return value.encode("ascii")
        except Exception as error:
            log.warning("Keyring unavailable, using a private key file: %s", error)
    if key_file.exists():
        return key_file.read_bytes().strip()
    value = Fernet.generate_key()
    _write_private_bytes(key_file, value)
    return value


class SavedLoginUnavailable(Exception):
    """The saved login cannot be read now (e.g. keyring locked); keep it."""


class SavedLoginInvalid(Exception):
    """The saved login is unusable and has been forgotten."""


def storage_description():
    if _paths()[2].exists() or _keyring() is None:
        return "a private file (no system keyring available)"
    return "your system keyring"


def saved_session_info():
    """Non-secret metadata for the remembered session, or None. Safe on the Tk thread."""
    meta, secret, _ = _paths()
    try:
        info = json.loads(meta.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(info, dict) or info.get("provider") not in ("microsoft", "gmail") or not secret.exists():
        return None
    return info


def save_session(provider, account, secrets):
    """Persist secrets (a JSON-able dict) for provider/account, replacing any previous session."""
    from cryptography.fernet import Fernet
    meta, secret, _ = _paths()
    token = Fernet(_create_key()).encrypt(json.dumps(secrets).encode("utf-8"))
    _write_private_bytes(secret, token)
    write_private_json(meta, {"version": 1, "provider": provider, "account": account})


def load_session(provider):
    """Return the saved secrets for provider. Raises SavedLoginInvalid if unusable."""
    from cryptography.fernet import Fernet, InvalidToken
    info = saved_session_info()
    if info is None or info["provider"] != provider:
        raise SavedLoginInvalid("No saved login for this provider")
    key = _read_key()
    if key is None:
        forget_session()
        raise SavedLoginInvalid("The key for the saved login is missing")
    try:
        data = Fernet(key).decrypt(_paths()[1].read_bytes())
        return json.loads(data)
    except (InvalidToken, OSError, ValueError) as error:
        forget_session()
        raise SavedLoginInvalid("The saved login could not be decrypted") from error


def forget_session():
    """Delete the saved session. The keyring key is kept for reuse."""
    for path in _paths()[:2]:
        path.unlink(missing_ok=True)
