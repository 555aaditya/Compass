"""Password encryption shared with the jobs page: PBKDF2-SHA256 -> AES-256-GCM, the same as the browser's WebCrypto.
The page decrypts the job list with your password; the page encrypts your feedback the same way for the scan to read."""
from __future__ import annotations

import base64
import json
import os

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

ITERATIONS = 250_000


def _key(password: str, salt: bytes) -> bytes:
    return PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=ITERATIONS).derive(password.encode())


def encrypt_json(obj, password: str) -> dict:
    salt, iv = os.urandom(16), os.urandom(12)
    ct = AESGCM(_key(password, salt)).encrypt(iv, json.dumps(obj, separators=(",", ":")).encode(), None)
    b = lambda x: base64.b64encode(x).decode()  # noqa: E731
    return {"v": 1, "kdf": "PBKDF2-SHA256", "iter": ITERATIONS, "salt": b(salt), "iv": b(iv), "ct": b(ct)}


def decrypt_json(blob: dict, password: str):
    d = lambda k: base64.b64decode(blob[k])  # noqa: E731
    key = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=d("salt"), iterations=int(blob.get("iter", ITERATIONS))).derive(password.encode())
    return json.loads(AESGCM(key).decrypt(d("iv"), d("ct"), None))
