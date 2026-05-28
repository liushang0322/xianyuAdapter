import base64
import hmac
import hashlib
import os


def _stream(secret, nonce, size):
    out = b""
    counter = 0
    while len(out) < size:
        counter_bytes = counter.to_bytes(4, "big")
        out += hashlib.sha256(secret.encode("utf-8") + nonce + counter_bytes).digest()
        counter += 1
    return out[:size]


def encrypt_text(value, secret):
    if value is None:
        return None
    raw = value.encode("utf-8")
    nonce = os.urandom(16)
    stream = _stream(secret, nonce, len(raw))
    cipher = bytes([a ^ b for a, b in zip(raw, stream)])
    return base64.urlsafe_b64encode(nonce + cipher).decode("ascii")


def decrypt_text(value, secret):
    if value is None:
        return None
    raw = base64.urlsafe_b64decode(value.encode("ascii"))
    nonce = raw[:16]
    cipher = raw[16:]
    stream = _stream(secret, nonce, len(cipher))
    plain = bytes([a ^ b for a, b in zip(cipher, stream)])
    return plain.decode("utf-8")


def content_hash(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def sign_payload(secret, timestamp, body):
    if not isinstance(body, str):
        body = str(body)
    msg = (str(timestamp) + "." + body).encode("utf-8")
    return hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()


def verify_signature(secret, timestamp, body, signature):
    expected = sign_payload(secret, timestamp, body)
    return hmac.compare_digest(expected, signature or "")


def mask_secret(value, keep=4):
    if not value:
        return ""
    if len(value) <= keep * 2:
        return "*" * len(value)
    return value[:keep] + "*" * 8 + value[-keep:]
