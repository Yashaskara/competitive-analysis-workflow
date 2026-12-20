"""Small, dependency-light security helpers."""

import hashlib
import hmac
import secrets
import time

from cryptography.fernet import Fernet, InvalidToken

API_KEY_PREFIX = "cak_"


def generate_api_key() -> str:
    return API_KEY_PREFIX + secrets.token_urlsafe(32)


def hash_api_key(api_key: str) -> str:
    # API keys are 256-bit random values, so a fast hash is sufficient (no brute-force risk
    # as with human passwords). Lookups use the hash; the plaintext is never stored.
    return hashlib.sha256(api_key.encode()).hexdigest()


class TokenCipher:
    """Encrypts OAuth refresh tokens at rest (Fernet: AES-128-CBC + HMAC-SHA256)."""

    def __init__(self, key: str):
        self._fernet = Fernet(key.encode())

    def encrypt(self, plaintext: str) -> str:
        return self._fernet.encrypt(plaintext.encode()).decode()

    def decrypt(self, ciphertext: str) -> str:
        try:
            return self._fernet.decrypt(ciphertext.encode()).decode()
        except InvalidToken as exc:  # wrong key or tampered value
            raise ValueError("stored token could not be decrypted") from exc


def sign_state(secret: str, nonce: str) -> str:
    sig = hmac.new(secret.encode(), nonce.encode(), hashlib.sha256).hexdigest()
    return f"{nonce}.{sig}"


def verify_state(secret: str, state: str) -> str | None:
    """Return the nonce if the signature is valid, else None."""
    nonce, _, sig = state.partition(".")
    if not nonce or not sig:
        return None
    expected = hmac.new(secret.encode(), nonce.encode(), hashlib.sha256).hexdigest()
    return nonce if hmac.compare_digest(expected, sig) else None


def callback_signature(secret: str, timestamp: str, body: bytes) -> str:
    message = timestamp.encode() + b"." + body
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def verify_callback(secret: str, timestamp: str | None, signature: str | None, body: bytes, max_skew: int) -> bool:
    if not timestamp or not signature:
        return False
    try:
        ts = int(timestamp)
    except ValueError:
        return False
    if abs(time.time() - ts) > max_skew:
        return False
    expected = callback_signature(secret, timestamp, body)
    return hmac.compare_digest(expected, signature)
