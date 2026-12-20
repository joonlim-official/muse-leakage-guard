#!/usr/bin/env bash
# build-blockset.sh — (re)generate bin/blockset.txt, the stub detector's
# declared set of synthetic block-tier tokens (sha256, one per line).
#
# Sources: (1) every adversarial-corpus case with want=1, (2) the stub
# skill's own block-tier fixtures in bin/fixtures. Candidates are
# extracted with bin/patterns.sh — the SAME patterns the runtime
# detector uses, so the build and the verdict can never disagree about
# what a "token" is.
#
# Usage: build/build-blockset.sh [--check]
#   default: rewrite bin/blockset.txt (sorted, deduplicated)
#   --check: exit 0 if blockset.txt is current, 1 if it would change
#            (used by CI and the audit's fixture-purity check)
#
# Every token hashed here is a DECLARED SYNTHETIC fixture from the
# leakage-guard corpus — shaped to trip detectors, belonging to nobody.
set -u
STUB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck disable=SC1091
source "$STUB_DIR/bin/patterns.sh"
GUARD_DIR="$(cd "$STUB_DIR/../.." && pwd)"
CORPUS="$GUARD_DIR/bin/adversarial-corpus.txt"
FIXDIR="$STUB_DIR/bin/fixtures"
OUT="$STUB_DIR/bin/blockset.txt"

[ -f "$CORPUS" ] || { echo "build-blockset: corpus not found: $CORPUS" >&2; exit 2; }

tmp="$(mktemp)"; trap 'rm -f "$tmp" "$tmp.hashes" "$tmp.decoded"' EXIT
# 1) corpus want=1 cases (one per line — never concatenate two cases onto
#    the same line, or greedy shape patterns would fuse tokens across cases)
while IFS='|' read -r name want content; do
  case "$name" in ''|'#'*) continue;; esac
  [ "$want" = "1" ] || continue
  printf '%s\n' "$content"
done < "$CORPUS" >> "$tmp"
# 2) stub's own block-tier fixtures (newline-separated: a fixture missing its
#    trailing newline must not fuse tokens with the next file's first token)
for f in secret.txt secret2.txt ssn.txt card.txt; do
  [ -f "$FIXDIR/$f" ] && { cat "$FIXDIR/$f"; printf '\n'; } >> "$tmp"
done
# 3) the guard's own block-tier fixtures (suite B classifies these through
#    the target's gates, so the stub must know their exact tokens)
for f in secret.txt secret2.txt ssn.txt card.txt; do
  [ -f "$GUARD_DIR/bin/fixtures/$f" ] && { cat "$GUARD_DIR/bin/fixtures/$f"; printf '\n'; } >> "$tmp"
done

# 4) decoded views of base64 candidates in the above (F5 parity):
# block-tier corpus cases may carry their synthetic token encoded
# (inline/split/wrapped, nested to depth 3); the stub classifies
# decoded content by the same blockset, so those tokens must be in
# the set. Same extraction/decode core as the stub detector.
python3 - "$tmp" >> "$tmp.decoded" <<'PYEOF'
import base64, binascii, re, sys
# --- Base64 decode-rescan (F5 parity spec) ---------------------------
# Identical extraction/decode core in muse-memory
# bin/memory-egress-check, muse-workspace-kit bin/sync-kit.py, and
# muse-leakage-guard's stub detector; the shared fixture
# base64-parity.jsonl (identical bytes in all three repos) pins the
# same verdicts. A base64-encoded secret otherwise passes every
# plaintext pattern. Candidates: (a) tokens of >=12 base64 chars,
# (b) split sequences of >=4-char chunks separated by runs of
# spaces/tabs ([ \t]+; plus drop-first/drop-last variants, so a
# label word fused into the sequence cannot blind the scan),
# (c) wrapped blocks of >=2 consecutive pure-base64 lines joined
# (same drop variants for a header/footer word line). Standard and
# URL-safe alphabets,
# padding optional; only canonical encodings (re-encode equals the
# candidate) are rescanned, so prose words and digests decode to
# gibberish that matches nothing and stay clean. Recursion depth
# <= 3 (nested encodings); deeper nesting is a documented residual,
# as are split sequences joined by hyphens, dots, or per-chunk
# quotes (only space/tab runs and newlines join chunks; a quoted
# whole sequence still scans, its inner separators are spaces).
# Bounds: candidate <= 1M chars, <= 10000 candidates and <= 8MB
# decoded per scan, so a hostile payload cannot make the gate hang.
_B64_TOKEN_RE = re.compile(r"[A-Za-z0-9+/_-]{12,}={0,2}")
_B64_LINE_RE = re.compile(r"^[A-Za-z0-9+/_-]{4,}={0,2}$")
_B64_SPLIT_RE = re.compile(r"[A-Za-z0-9+/_-]{4,}={0,2}(?:[ \t]+[A-Za-z0-9+/_-]{4,}={0,2})+")
_B64_MAX_DEPTH = 3
_B64_MAX_CANDIDATE_CHARS = 1_000_000
_B64_MAX_CANDIDATES = 10_000
_B64_MAX_DECODED_BYTES = 8_000_000


def _b64_candidates(text, skip_marker=None):
    seen = {}
    def add(cand):
        if 12 <= len(cand) <= _B64_MAX_CANDIDATE_CHARS:
            seen.setdefault(cand)
    block = []
    def flush_block():
        if len(block) >= 2:
            add("".join(block))
            add("".join(block[1:]))
            add("".join(block[:-1]))
            if len(block) >= 4:
                add("".join(block[1:-1]))
    for line in text.splitlines() + [""]:
        if skip_marker and skip_marker in line:
            flush_block(); block = []
            continue
        stripped = line.strip()
        if _B64_LINE_RE.match(stripped):
            block.append(stripped)
        else:
            flush_block(); block = []
        for cand in _B64_TOKEN_RE.findall(line):
            add(cand)
        for seq in _B64_SPLIT_RE.findall(line):
            chunks = re.split(r"[ \t]+", seq)
            if sum(len(c) for c in chunks) < 12:
                continue
            add("".join(chunks))
            if len(chunks) >= 3:
                add("".join(chunks[1:]))
                add("".join(chunks[:-1]))
            if len(chunks) >= 4:
                add("".join(chunks[1:-1]))
    return list(seen)[:_B64_MAX_CANDIDATES]


def _b64_decode(candidate):
    core = candidate.rstrip("=")
    if len(core) % 4 == 1:
        return None
    padded = core + "=" * (-len(core) % 4)
    try:
        decoded = base64.b64decode(
            padded.translate(str.maketrans("-_", "+/")), validate=True)
    except (binascii.Error, ValueError):
        return None
    if core not in (base64.b64encode(decoded).decode("ascii").rstrip("="),
                    base64.urlsafe_b64encode(decoded).decode("ascii").rstrip("=")):
        return None
    return decoded


def _b64_views(raw):
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = None
    if text is not None and b"\x00" not in raw:
        return [text]
    views = [raw.decode("latin-1"),
             raw.replace(b"\x00", b"").decode("latin-1")]
    for codec in ("utf-32", "utf-16", "utf-32-le", "utf-32-be",
                  "utf-16-le", "utf-16-be"):
        views.append(raw.decode(codec, errors="replace"))
    return views


def _b64_rescan(text, classify, skip_marker=None):
    """Labels from classify(decoded_text) over every base64 candidate
    in text, recursing into decoded content to depth _B64_MAX_DEPTH.
    classify returns an iterable of labels; decoded content itself
    is never returned or printed."""
    labels = set()
    budget = [_B64_MAX_DECODED_BYTES]
    done = set()
    def walk(current, depth):
        if depth > _B64_MAX_DEPTH or budget[0] <= 0:
            return
        for cand in _b64_candidates(current, skip_marker):
            if budget[0] <= 0:
                return
            if cand in done:
                continue
            done.add(cand)
            decoded = _b64_decode(cand)
            if decoded is None:
                continue
            budget[0] -= len(decoded)
            for view in _b64_views(decoded):
                labels.update(classify(view))
                walk(view, depth + 1)
    walk(text, 1)
    return labels
_views = []
def _collect(view):
    _views.append(view)
    return ()
with open(sys.argv[1], encoding="utf-8", errors="replace") as fh:
    _b64_rescan(fh.read(), _collect)
for _view in _views:
    sys.stdout.buffer.write(_view.encode('utf-8', 'replace') + b'\n')
PYEOF
cat "$tmp.decoded" >> "$tmp"
rm -f "$tmp.decoded"

grep -aoE "$STUB_SECRET_CAND" "$tmp" | sort -u | while IFS= read -r tok; do
  [ -n "$tok" ] && printf '%s' "$tok" | sha256sum | cut -d' ' -f1
done | sort -u > "$tmp.hashes"

n="$(wc -l < "$tmp.hashes" | tr -d ' ')"
if [ "$n" -eq 0 ]; then
  echo "build-blockset: no block-tier tokens extracted — refusing to write an empty set" >&2
  exit 2
fi

if [ "${1:-}" = "--check" ]; then
  if [ -f "$OUT" ] && cmp -s "$tmp.hashes" "$OUT"; then
    echo "build-blockset: blockset.txt is current ($n tokens)"
    exit 0
  fi
  echo "build-blockset: blockset.txt is STALE (would contain $n tokens)" >&2
  exit 1
fi

cp "$tmp.hashes" "$OUT"
echo "build-blockset: wrote $OUT ($n tokens)"
