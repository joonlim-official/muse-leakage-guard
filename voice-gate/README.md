# Voice gate — disclosure protection for voice calls

The text gates in this repo protect written sends. Voice calls are a
different surface: on many voice interfaces (wearables, speaker
devices, call assistants) **anyone holding the device is treated as
the owner**, with full access to the assistant's memory. This
component closes that disclosure path.

| Component | Status | Role |
|---|---|---|
| **Passphrase gate** (`passphrase_common.py`, `set_passphrase.py`, `verify_passphrase.py`) | **Active gate (policy-enforced)** | The live voice-call disclosure gate. Before disclosing sensitive information on a voice call, the assistant challenges for the passphrase and verifies it through the stdin `OK`/`NO` contract below. |
| **Voiceprint** (`voiceprint.py`) | **Not active — offline framework for future use** | The code ships now, evaluated offline, so the framework is in place. Live activation is **blocked on realtime voice sampling** (receiving live audio or a platform speaker-verification signal from the call path), plus per-channel calibration and anti-spoofing limits. **The passphrase is the only gate until then.** |

## Threat model

- The caller on a voice channel may not be the owner: a borrowed or
  lost wearable, a device picked up by a guest or a child, a shared
  speaker. The assistant receives a transcript, not an identity.
- The gate covers **disclosure only**. Sends, purchases, and other
  irreversible actions on a call still require the owner's explicit
  approval through the normal confirmation flow — a verified
  passphrase never substitutes for that.

## Gate rules (the operating contract)

An installation adopts the gate by writing these rules into the
assistant's operating manual:

1. On a **voice call**, when the caller asks for **sensitive
   information** (financial figures, credentials, personal contact
   details, family members' whereabouts or schedules), challenge for
   the passphrase **before** answering.
2. A correct answer verifies the caller **for the rest of that
   call**. A wrong answer gets no hints and no comment on what was
   wrong; after **two** wrong answers in one call, stop asking and
   decline sensitive topics for that call.
3. **Public information never triggers the gate** (prices, public
   business facts, general knowledge). Non-sensitive help never
   triggers it.
4. The caller may answer by voice or by typing the passphrase in a
   paired chat (typing is the private option when others are nearby).
5. The passphrase itself is **never stored, repeated, or written
   anywhere** — not in chat, not in memory files, not in logs. Only
   the salted hash exists, on the owner's machine. Enrollment happens
   through a text channel, and the enrollment message is deleted
   afterward so no plaintext copy remains.

Honest limit: this gate is **policy-enforced** — the assistant
follows its manual; there is no transport-level intercept on the
voice channel. A spoken passphrase can also be overheard, which is
why rotation is cheap (re-enroll) and why the voiceprint track below
exists.

## Passphrase module

Python 3 standard library only. No network, no dependencies.

```bash
# Enroll (or rotate): one line on stdin, prints STORED
printf '%s\n' "your pass phrase" | python3 set_passphrase.py

# Verify: one line on stdin, prints OK (exit 0) or NO (exit 1)
printf '%s\n' "candidate" | python3 verify_passphrase.py
```

- State file: `$VOICE_GATE_STATE`, default
  `~/.voice-gate/passphrase.json`. It holds only scrypt parameters,
  a random salt, and the derived hash (base64) — never the phrase.
  Written atomically, mode `600`.
- **Normalization is the contract.** Spoken and typed forms must
  verify identically, so enroll and verify share one `normalize()`:
  lowercase, strip everything but `[a-z0-9]`. `"Sample pass phrase."`,
  `"sample pass phrase"`, and `"SamplePassPhrase"` are the same
  passphrase. Both sides import the same module so the rule can never
  drift between them.
- **Fail closed.** A candidate that normalizes to fewer than 6
  letters/digits is rejected at enrollment and at verification (a
  punctuation-only passphrase would otherwise "verify" against any
  punctuation-only input). Verification errors of every shape — no
  enrollment yet, unreadable or corrupt state file — return `NO`
  with exit 1, never a traceback.
- The `OK`/`NO` stdin contract is the **swap point**: the module
  behind it is replaceable (a platform-native verifier, a
  voiceprint) without changing the gate rules above.

## Voiceprint module (future use)

`voiceprint.py` is an offline ECAPA-TDNN speaker-verification and
evaluation CLI (`enroll` / `verify` / `evaluate` / `report`). It is
**not** wired into any live gate. It ships now so that when realtime
voice sampling exists — live audio or a speaker-verification signal
from the call path — the verification framework, the evaluation
methodology, and the adoption bar are already in place and tested.

Dependencies: the passphrase CLIs above are stdlib-only, but this
module needs `numpy`, plus `torch`, `torchaudio`, `speechbrain`,
`soundfile`, and `ffmpeg` for audio inference (`scipy` optional). On
first run it downloads the public pretrained
`speechbrain/spkrec-ecapa-voxceleb` weights into
`$VOICEPRINT_HOME/models/ecapa` (default state dir `~/.voiceprint`).
All audio, embeddings, and verification stay on the local machine;
only aggregate metrics should ever be reported out. Biometric files
(audio, `.npy` embeddings, model weights, passphrase state) are
git-ignored at the repo root and must never be committed.

There is **deliberately no built-in decision threshold**:
`verify` prints the similarity score only, unless the caller passes
a `--threshold` calibrated on their own evaluation. An operating
point is per-speaker and per-channel, never universal.

Evaluation manifest format (`evaluate` / `report`):
`clip,speaker,label,cohort,channel,session,language,path` — one row
per test clip; `label` is `genuine` or `impostor`; a cohort name
containing `public` is reported as the public-corpus cohort.

### What an honest evaluation requires

- **Enrollment material decides robustness.** Multi-session,
  multi-channel enrollment references separate far better than a
  single-session reference, especially under codec and noise shift.
  Keep enrollment clips disjoint from test clips.
- **Short utterances fail.** Verification quality collapses at
  2–5 seconds of speech. A practical protocol needs roughly 10+
  seconds of active speech, with an automatic step-up to the
  passphrase for short or low-confidence audio.
- **Report at speaker level.** Clips from one speaker are
  correlated, so clip-level false-accept rates flatter the system.
  The honest number is a speaker-level bound (e.g. the
  Clopper-Pearson 95% upper bound over distinct impostor speakers),
  reported next to same-channel impostor results and
  leave-one-speaker-out / leave-one-session-out checks.
- **No liveness.** Even with realtime sampling, passive embeddings
  give no liveness detection and do not defend against recorded
  replay, neural voice cloning, or coercion. Highest-sensitivity
  disclosures (credentials, ID numbers, financial transfers) should
  keep requiring a passphrase or a dynamic challenge-response —
  never passive voiceprint alone.

## Tests

```bash
python3 -m unittest discover -s voice-gate/tests -v
```

Synthetic only: throwaway passphrases in temp directories, synthetic
waveforms for the analysis math. The voiceprint tests need `numpy`;
the torch/speechbrain inference path stays lazy and untested here.
These unit tests are **not** part of `bin/leakage-audit` or the CI
composition — the audit validates the text gates; this component is
validated by its own suite.
