#!/usr/bin/env python3
"""Shared passphrase mechanics - single source of truth for the gate.

verify_passphrase.py and set_passphrase.py both import from here, so a
normalization or KDF change lands in one place and can never drift
between enroll and verify (an enroll/verify normalization drift
is exactly the failure this prevents). The hash file holds only scrypt params + salt + hash
(base64); the passphrase itself never appears here or in any log.
"""
import base64, hashlib, hmac, json, os, re

DEFAULT_STATE_PATH = "~/.voice-gate/passphrase.json"

def state_path():
    """Resolve the hash-file path at call time.

    VOICE_GATE_STATE wins when set (an empty value counts as unset);
    the result is absolute so a bare filename can never produce an
    empty dirname downstream."""
    raw = os.environ.get("VOICE_GATE_STATE") or DEFAULT_STATE_PATH
    return os.path.abspath(os.path.expanduser(raw))

# scrypt cost: n=16384 fits OpenSSL's default memory cap
# (n=32768 can fail at enrollment). Verify reads params from the JSON, so a
# re-enrollment with new params needs no code change.
DEFAULT_N, DEFAULT_R, DEFAULT_P, DEFAULT_DKLEN = 16384, 8, 1, 64

MIN_NORMALIZED_LEN = 6

def normalize(s):
    """Spoken candidates arrive with case, spaces and sentence punctuation
    ("Sample pass phrase."). Strip everything but lowercase alphanumerics."""
    return re.sub(r"[^a-z0-9]", "", s.lower())

def _require_usable(candidate):
    """Fail closed on candidates that normalize to (near-)nothing.

    A passphrase made only of punctuation or non-ASCII characters would
    normalize to "" — and then ANY such input would verify. Enroll and
    verify both reject these instead of hashing/comparing emptiness.
"""
    if len(normalize(candidate)) < MIN_NORMALIZED_LEN:
        raise ValueError(
            "passphrase must contain at least "
            f"{MIN_NORMALIZED_LEN} letters or digits after normalization")

def derive(candidate, salt, n, r, p, dklen):
    return hashlib.scrypt(normalize(candidate).encode("utf-8"),
                          salt=salt, n=n, r=r, p=p, dklen=dklen)

def load(path=None):
    with open(path or state_path()) as f:
        return json.load(f)

def verify(candidate, path=None):
    _require_usable(candidate)
    d = load(path)
    salt = base64.b64decode(d["salt"])
    expected = base64.b64decode(d["hash"])
    derived = derive(candidate, salt, int(d["n"]), int(d["r"]), int(d["p"]),
                     len(expected))
    return hmac.compare_digest(derived, expected)

def enroll(candidate, path=None):
    """Hash and atomically store a new passphrase. Returns STORED."""
    _require_usable(candidate)
    import tempfile
    salt = os.urandom(16)
    dk = derive(candidate, salt, DEFAULT_N, DEFAULT_R, DEFAULT_P, DEFAULT_DKLEN)
    data = {"kdf": "scrypt", "n": DEFAULT_N, "r": DEFAULT_R, "p": DEFAULT_P,
            "salt": base64.b64encode(salt).decode(),
            "hash": base64.b64encode(dk).decode()}
    target = path or state_path()
    d = os.path.dirname(target)
    if d:
        os.makedirs(d, mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".passphrase-")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f)
        os.chmod(tmp, 0o600)
        os.replace(tmp, target)
    except Exception:
        os.unlink(tmp)
        raise
    return "STORED"
