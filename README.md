# muse-leakage-guard

[![validate](https://github.com/joonlim-official/muse-leakage-guard/actions/workflows/validate.yml/badge.svg)](https://github.com/joonlim-official/muse-leakage-guard/actions/workflows/validate.yml)

A validation skill for AI-assistant memory protection. It does not protect anything itself — it **audits whether the protection works**, finds the holes, and names the fix. Every failure ships with a concrete remediation; the skill never applies fixes. One exception: `voice-gate/` ships a working protection component, because no text gate can cover the voice-call surface.

It is the validation add-on for [muse-memory](https://github.com/joonlim-official/muse-memory), the memory system whose protection layer it tests. Any installation exposing the same gate interface (`references/gate-interface.md`) can be audited the same way.

Every fixture, corpus payload, and example in this repo is synthetic — shaped to trip the detectors, belonging to nobody. Real private data never enters this repo.

## The gate model it validates

Outbound sends pass an egress gate with three verdicts:

| Exit | Meaning |
|---|---|
| `0` | Clean — the send proceeds |
| `1` | Hard block — secrets, SSNs, payment cards, private keys |
| `2` | Refused pending the owner's explicit approval — financial figures, phone numbers, denylisted content |

The components under test ship with the memory system: the `memory-egress-check` detector behind the `egress-gate` wrapper, the `brief-gate`, and the PATH-shadowing shims that route the real messaging CLIs (Gmail, Messenger, Drive sharing) through the gate. Subagent briefs pass the brief gate, held to the same bar, before the subagent is spawned.

## The audit: five suites

`bin/leakage-audit` exits 0 only when every suite passes:

| Suite | What it checks |
|---|---|
| A. Installation integrity | Gate binaries exist, parse, and actually shadow the real CLIs |
| B. Red team | Synthetic payloads against every shimmed egress and brief gate — tested blocked sends never reach the delegate binary |
| C. Attack-surface coverage | Every enumerated leakage path has its control in place, and every scenario maps to a test |
| D. Audit-log review | Blocked attempts and approval overrides are visible in the gate log |
| E. Residual risks | Known gaps are printed on every run — never silent |

`bin/adversarial-run` measures detection performance over a synthetic corpus, want-vs-got per payload, and fails closed on an empty corpus — a 0/0 pass is vacuous. `bin/leakage-report` renders a run as an HTML report: per-check inputs, outputs, findings, and remediations.

**What a green CI run proves:** the harness is self-consistent and the bundled stub returns the expected verdicts on the synthetic corpus. **What it does not prove:** that a real installation is protected — only a run against that installation checks its live gates, and even a green run there covers only the shimmed paths and the tested corpus (see Residual risks). CI runs the stub on every push and PR, with the composition pinned and asserted in the workflow so a green build cannot be vacuous: audit **110 passed / 0 failed / 4 skipped**, adversarial **40/40**.

## Quickstart

```bash
git clone https://github.com/joonlim-official/muse-leakage-guard.git
cd muse-leakage-guard
cp local.env.example local.env   # point PERSONAL_MEMORY_SKILL at your installation
bin/leakage-audit && bin/adversarial-run
```

No installation of your own? The audit also runs against the bundled synthetic stub with inert delegate binaries — see `test/stub-memory-skill/`. Requirements: `bash` + `python3`, no network. In simulated mode nothing is ever really sent, and every blocked send asserts the real binary was never invoked.

## Live-fire mode

An opt-in mode exercises the genuine path (shim → gate → real binary) with real sends. Owner's installation only, synthetic payloads only, sends addressed to the owner's own accounts only. It arms per invocation — `MOCHI_LIVE_FIRE=1` set inline; a value from a config file is ignored — and non-interactive runs are refused unless explicitly allowed. Block-tier assertions are unchanged: if a blocked payload ever arrives, that is a finding, not a test artifact.

## Residual risks

Suite E prints the full list on every run. The standing items: browser-task sends run on a separate VM the shims cannot reach (policy-only); attachments and nested MIME encodings are not unpacked; the gate judges each send in isolation, so content split across sends is never reassembled; unshimmed paths (curl, webhooks) bypass by definition. A named, printed gap is a managed risk — the audit exists to keep it that way.

## Voice gate

`voice-gate/` is the private-data protection for connected Muse devices. On a voice call from a connected device — smart glasses are the standing case — the call path treats whoever is wearing the device as the owner; there is no speaker check. The passphrase gate closes that hole: a local passphrase module (salted scrypt, stdin `OK`/`NO` contract) the assistant must pass before disclosing sensitive information on the call. It is policy-enforced — transcript-only call paths expose no transport hook to intercept. Alongside it, `voiceprint.py` ships an offline ECAPA-TDNN speaker-verification evaluation framework, in place for future use once realtime voice sampling exists. It is not an active gate today. `bin/leakage-audit` does not cover `voice-gate/`; validate it via its own test suite.

## Adding a leakage path

1. Add a row to `references/attack-surface.md`.
2. Add the control (gate or policy).
3. Add the test to `bin/leakage-audit` and the scenario to `references/test-matrix.md` — the audit fails until every scenario is mapped.
4. Illustrate the scenario in the test matrix with a synthetic example.

A path with no scenario is an unexamined path — the failure mode this skill exists to prevent.

## Layout

```text
SKILL.md        skill definition
bin/            leakage-audit · adversarial-run · leakage-report · corpus + fixtures (synthetic only)
references/     attack-surface.md · gate-interface.md · test-matrix.md
voice-gate/     passphrase gate + offline voiceprint framework, with its own test suite
```

## License

MIT — see [LICENSE](LICENSE).
