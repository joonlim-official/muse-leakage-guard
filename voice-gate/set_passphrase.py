#!/usr/bin/env python3
"""Enroll (or re-enroll) the voice-call passphrase.
Interface contract: in: passphrase, one line, stdin. out: "STORED".
Stores ONLY a scrypt hash of the normalized form via passphrase_common,
writes the hash file (VOICE_GATE_STATE, default
~/.voice-gate/passphrase.json) atomically, mode 600.
Never prints the passphrase or the hash."""
import sys
from passphrase_common import enroll

def main():
    candidate = sys.stdin.readline().rstrip("\r\n")
    if not candidate:
        print("EMPTY")
        return 1
    try:
        print(enroll(candidate))
    except ValueError as e:
        print(f"REJECTED: {e}")
        return 1
    return 0

if __name__ == "__main__":
    sys.exit(main())
