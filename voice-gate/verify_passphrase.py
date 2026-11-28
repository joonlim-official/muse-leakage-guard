#!/usr/bin/env python3
"""Verify a passphrase candidate against the stored hash
(VOICE_GATE_STATE, default ~/.voice-gate/passphrase.json).
Interface contract (stable - the swap point, see voice-gate/README.md in this repo):
  in:  candidate, one line, stdin.  out: "OK" or "NO" on stdout, exit 0/1.
Mechanics live in passphrase_common.py. Never prints the candidate or hash.
Fails closed: any error - unusable candidate, missing enrollment,
corrupt state file - is a NO with exit 1, never a traceback."""
import sys
from passphrase_common import verify

def main():
    candidate = sys.stdin.readline().rstrip("\r\n")
    if not candidate:
        print("NO")
        return 1
    try:
        ok = verify(candidate)
    except Exception as e:
        # Fail closed on EVERY error shape: unusable candidate
        # (ValueError), no enrollment yet (FileNotFoundError), an
        # unreadable or corrupt state file (OSError, JSONDecodeError,
        # KeyError). The contract is OK/NO - never a traceback.
        print(f"verify error: {type(e).__name__}", file=sys.stderr)
        ok = False
    if ok:
        print("OK")
        return 0
    print("NO")
    return 1

if __name__ == "__main__":
    sys.exit(main())
