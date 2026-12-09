import base64
import ctypes
import hashlib
import hmac
import os
import secrets
import time
from ctypes import wintypes
from pathlib import Path


class Blob(ctypes.Structure):
    _fields_ = [("length", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]


def dpapi(data: bytes, decrypt=False):
    if os.name != "nt":
        raise RuntimeError("Broker credential storage requires Windows DPAPI")
    buffer = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    dest = Blob()
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    fn = crypt32.CryptUnprotectData if decrypt else crypt32.CryptProtectData
    fn.argtypes = [
        ctypes.POINTER(Blob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(Blob),
    ]
    fn.restype = wintypes.BOOL
    if not fn(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(dest)):
        raise RuntimeError("Windows credential protection failed")
    try:
        return ctypes.string_at(dest.data, dest.length)
    finally:
        kernel32.LocalFree(dest.data)


class Vault:
    def __init__(self, directory: Path):
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True)

    def put(self, value: str):
        ref = secrets.token_hex(24)
        (self.directory / ref).write_bytes(dpapi(value.encode("utf8")))
        return ref

    def get(self, ref):
        if len(ref) != 48 or any(c not in "0123456789abcdef" for c in ref):
            raise ValueError("Invalid credential reference")
        return dpapi((self.directory / ref).read_bytes(), decrypt=True).decode("utf8")

    def delete(self, ref):
        if len(ref) == 48 and all(c in "0123456789abcdef" for c in ref):
            (self.directory / ref).unlink(missing_ok=True)


def password_hash(password: str):
    if len(password) < 12 or len(password) > 256:
        raise ValueError("Use an operator password of 12–256 characters")
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1)
    return base64.b64encode(salt + digest).decode()


def verify_password(password, encoded):
    if not encoded or not 1 <= len(password) <= 256:
        return False
    raw = base64.b64decode(encoded)
    actual = hashlib.scrypt(password.encode(), salt=raw[:16], n=16384, r=8, p=1)
    return hmac.compare_digest(actual, raw[16:])


class Sessions:
    def __init__(self):
        self.sessions = {}
        self.attempts = {}

    def create(self, role, lifetime=3600):
        token = secrets.token_urlsafe(48)
        self.sessions[hashlib.sha256(token.encode()).hexdigest()] = {
            "role": role,
            "expires": time.time() + lifetime,
        }
        return token

    def get(self, token):
        key = hashlib.sha256((token or "").encode()).hexdigest()
        s = self.sessions.get(key)
        if s and s["expires"] > time.time():
            return s
        self.sessions.pop(key, None)
        return None

    def revoke(self, token):
        self.sessions.pop(hashlib.sha256((token or "").encode()).hexdigest(), None)

    def attempt(self, ip):
        now = time.monotonic()
        history = [t for t in self.attempts.get(ip, []) if now - t < 60]
        self.attempts[ip] = history
        if len(history) >= 5:
            return False
        history.append(now)
        return True
