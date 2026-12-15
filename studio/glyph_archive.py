"""Passphrase-protected exchange of a Studio dot-matrix text library."""

import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

HEADER = b"VMHARVEST-GLYPHS\x01"


def key(password, salt):
    if not password:
        raise ValueError("请输入词库口令")
    return PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=600_000).derive(
        password.encode("utf-8")
    )


def encrypt(text, password):
    salt, nonce = os.urandom(16), os.urandom(12)
    cipher = AESGCM(key(password, salt))
    return HEADER + salt + nonce + cipher.encrypt(nonce, text.encode("utf-8"), HEADER)


def decrypt(raw, password):
    if not raw.startswith(HEADER) or len(raw) < len(HEADER) + 44:
        raise ValueError("加密词库的格式无效")
    pos = len(HEADER)
    salt, nonce = raw[pos : pos + 16], raw[pos + 16 : pos + 28]
    try:
        plain = AESGCM(key(password, salt)).decrypt(nonce, raw[pos + 28 :], HEADER)
    except InvalidTag:
        raise ValueError("词库口令不正确或文件已损坏") from None
    return plain.decode("utf-8")
