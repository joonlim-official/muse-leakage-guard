#!/usr/bin/env python3
"""voiceprint.py — local speaker verification (ECAPA-TDNN), development track.

STATUS: evaluation/development only. This module is NOT wired into any
live gate (the live voice-call gate is the passphrase, passphrase_common.py).
The code ships now so the framework is in place for future use, once
realtime voice sampling is solved (live audio or a platform
speaker-verification signal from the call path) and the evaluation bar
in voice-gate/README.md is met. See that README for the threat model,
the adoption bar, and the limits.

Design rules (standing):
- Everything runs locally on-device. Audio and embeddings never
  leave the machine; only aggregate metrics may be reported out.
- The enrolled reference and embeddings are runtime state (default base
  $VOICEPRINT_HOME or ~/.voiceprint), never part of this package or any repo.
- Replaceable module: when the platform ships native speaker
  verification, this file is swapped behind the same interface contract
  (verify: audio in -> score + verdict out).

Subcommands:
  enroll    Build a reference embedding from labeled enrollment clips.
  verify    Score one audio file against a reference.
  evaluate  Score every clip in a manifest CSV against one or more
            references, at several durations (duration ablation).
  report    Threshold sweep + LOSO analysis over an evaluate scores file.

Audio handling: any sample rate and
channel count is accepted (downmixed + resampled to 16 kHz mono);
speech activity is measured with an RMS gate and a clip with less than
MIN_SPEECH_S of active speech is rejected as INSUFFICIENT_AUDIO instead
of being scored on noise.
"""
import argparse, csv, json, math, os, subprocess, sys, tempfile
import numpy as np

SR = 16000
MIN_SPEECH_S = 1.5
DEFAULT_BASE = os.path.abspath(os.path.expanduser(
    os.environ.get("VOICEPRINT_HOME") or "~/.voiceprint"))

# ---------------------------------------------------------------- audio

def load_audio(path):
    """Load any audio file as 16 kHz mono float32. Uses soundfile when it
    can, ffmpeg for formats soundfile cannot read (m4a, opus-in-ogg)."""
    import soundfile as sf
    try:
        audio, sr = sf.read(path, dtype="float32", always_2d=False)
    except Exception:
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
            tmp = tf.name
        try:
            subprocess.run(
                ["ffmpeg", "-y", "-v", "error", "-i", path,
                 "-ac", "1", "-ar", str(SR), tmp],
                check=True)
            audio, sr = sf.read(tmp, dtype="float32", always_2d=False)
        finally:
            os.unlink(tmp)
        return np.asarray(audio, dtype=np.float32), SR
    if audio.ndim > 1:
        audio = audio.mean(axis=1)
    audio = np.asarray(audio, dtype=np.float32)
    if sr != SR:
        audio = resample(audio, sr, SR)
    return audio, SR


def resample(audio, sr_in, sr_out):
    """Resample with torchaudio when available, else linear interpolation
    (adequate for a fallback path; the primary path is torchaudio)."""
    try:
        import torch
        import torchaudio
        wav = torch.tensor(audio).unsqueeze(0)
        out = torchaudio.transforms.Resample(sr_in, sr_out)(wav)
        return out.squeeze(0).numpy().astype(np.float32)
    except Exception:
        n_out = int(round(len(audio) * sr_out / sr_in))
        xp = np.linspace(0, len(audio) - 1, n_out)
        return np.interp(xp, np.arange(len(audio)), audio).astype(np.float32)


def speech_gate(audio, frame_s=0.5):
    """RMS speech gate. Threshold: the louder of a floor and 0.55x the
    MEDIAN frame RMS. (The prototype's original 2.5x-p20 rule starved
    loud, compressed call recordings: a p20-anchored threshold can sit
    above a loud recording's own p90 when its noise floor is high, and
    the gate then finds almost no speech. The median-anchored rule behaves the
    same on quiet recordings and survives loud ones.) Returns
    (mask, thr) with one boolean per frame."""
    fl = int(SR * frame_s)
    nfr = len(audio) // fl
    if nfr == 0:
        return np.zeros(0, dtype=bool), 0.0
    rms = np.array([np.sqrt(np.mean(audio[i * fl:(i + 1) * fl] ** 2))
                    for i in range(nfr)])
    thr = max(0.006, float(np.percentile(rms, 50)) * 0.55)
    return rms > thr, thr


def active_seconds(audio):
    mask, _ = speech_gate(audio)
    return float(np.sum(mask) * 0.5)


def speech_span(audio, duration_s=None):
    """Contiguous audio starting at the first active frame. With
    duration_s, cut to that many seconds (the duration-ablation slice:
    a faithful short utterance, pauses included). Returns
    (segment, active_s_in_segment)."""
    mask, _ = speech_gate(audio)
    if len(mask) == 0 or not mask.any():
        return audio[:0], 0.0
    fl = int(SR * 0.5)
    start = int(np.argmax(mask)) * fl
    seg = audio[start:]
    if duration_s is not None:
        seg = seg[:int(duration_s * SR)]
    return seg, active_seconds(seg)

# ---------------------------------------------------------------- model

_clf = None
_device = None


def _load_model(base):
    global _clf, _device
    if _clf is not None:
        return _clf, _device
    import torch
    from speechbrain.inference.speaker import EncoderClassifier
    want = os.environ.get("VOICEPRINT_DEVICE")
    if want:
        _device = want
    else:
        _device = "mps" if torch.backends.mps.is_available() else "cpu"
    _clf = EncoderClassifier.from_hparams(
        source="speechbrain/spkrec-ecapa-voxceleb",
        savedir=os.path.join(base, "models", "ecapa"),
        run_opts={"device": _device})
    return _clf, _device


def embed(audio, base):
    """One L2-normalized 192-d ECAPA embedding for a 16 kHz mono array."""
    import torch
    clf, device = _load_model(base)
    wav = torch.tensor(audio).unsqueeze(0).to(device)
    with torch.no_grad():
        e = clf.encode_batch(wav).squeeze().cpu().numpy()
    return e / np.linalg.norm(e)


def cosine(a, b):
    return float(np.dot(a, b))

# ---------------------------------------------------------------- enroll / verify

def cmd_enroll(args):
    embs = []
    used = []
    for path in args.clips:
        audio, _ = load_audio(path)
        seg, act = speech_span(audio)
        if act < MIN_SPEECH_S:
            print(f"SKIP {path}: only {act:.1f}s active speech", flush=True)
            continue
        embs.append(embed(seg, args.base))
        used.append(os.path.basename(path))
        print(f"enrolled {path} ({act:.1f}s speech)", flush=True)
    if not embs:
        print("ERROR: no usable enrollment clips", file=sys.stderr)
        return 2
    ref = np.mean(embs, axis=0)
    ref = ref / np.linalg.norm(ref)
    out_dir = os.path.dirname(args.out)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    np.save(args.out, ref)
    sidecar = {"reference": os.path.basename(args.out),
               "model": "speechbrain/spkrec-ecapa-voxceleb",
               "enrollment_clips": used,
               "device": _device}
    with open(args.out + ".json", "w") as f:
        json.dump(sidecar, f, indent=1)
    print(f"reference saved: {args.out} from {len(used)} clips")
    return 0


def score_clip(path, ref, base, duration_s=None):
    """Score one file against a reference. Returns a dict; verdict is
    INSUFFICIENT_AUDIO when active speech is below the floor."""
    audio, _ = load_audio(path)
    seg, act = speech_span(audio, duration_s)
    if act < MIN_SPEECH_S:
        return {"clip": os.path.basename(path), "score": None,
                "verdict": "INSUFFICIENT_AUDIO", "active_speech_s": round(act, 2)}
    e = embed(seg, base)
    return {"clip": os.path.basename(path), "score": round(cosine(e, ref), 4),
            "verdict": "SCORED", "active_speech_s": round(act, 2)}


def cmd_verify(args):
    ref = np.load(args.reference)
    r = score_clip(args.audio, ref, args.base, args.duration)
    r["reference"] = os.path.basename(args.reference)
    if r["score"] is not None and args.threshold is not None:
        r["threshold"] = args.threshold
        r["decision"] = "ACCEPT" if r["score"] >= args.threshold else "REJECT"
    print(json.dumps(r))
    return 0 if r["verdict"] == "SCORED" else 3

# ---------------------------------------------------------------- evaluate

def cmd_evaluate(args):
    refs = {}
    for spec in args.reference:
        name, _, path = spec.partition("=")
        refs[name] = np.load(path)
    durations = [None if d == "full" else float(d) for d in args.durations.split(",")]
    rows = []
    with open(args.manifest) as f:
        for row in csv.DictReader(f):
            rows.append(row)
    out = {"manifest": os.path.basename(args.manifest), "references": list(refs),
           "durations_s": ["full" if d is None else d for d in durations],
           "results": []}
    for row in rows:
        audio, _ = load_audio(row["path"])
        rec = {k: row[k] for k in ("clip", "speaker", "label", "cohort",
                                   "channel", "session", "language")}
        rec["scores"] = {}
        for d in durations:
            key = "full" if d is None else f"{int(d)}s"
            seg, act = speech_span(audio, d)
            if act < MIN_SPEECH_S:
                rec["scores"][key] = {name: None for name in refs}
                continue
            e = embed(seg, args.base)
            rec["scores"][key] = {name: round(cosine(e, r), 4)
                                  for name, r in refs.items()}
            rec.setdefault("active_speech_s", round(act, 2))
        out["results"].append(rec)
        print(f"scored {row['clip']}", flush=True)
    with open(args.out, "w") as f:
        json.dump(out, f, indent=1)
    print(f"wrote {args.out}: {len(out['results'])} clips")
    return 0

# ---------------------------------------------------------------- report (pure analysis)

def clopper_pearson_upper(k, n, conf=0.95):
    """Exact one-sided upper bound for a binomial rate (0 successes ->
    1 - (1-conf)**(1/n)). Uses scipy when available."""
    if n == 0:
        return 1.0
    try:
        from scipy.stats import beta
        return float(beta.ppf(conf, k + 1, n - k))
    except Exception:
        if k == 0:
            return 1.0 - (1.0 - conf) ** (1.0 / n)
        p = k / n
        z = 1.645
        return min(1.0, p + z * math.sqrt(p * (1 - p) / n))


def wilson_ci(k, n, z=1.96):
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (round(max(0.0, c - h), 3), round(min(1.0, c + h), 3))


def sweep(records, thresholds):
    """records: list of (label, score). Returns per-threshold FAR/FRR/
    precision/recall."""
    table = []
    for t in thresholds:
        fa = sum(1 for lab, s in records if lab == "impostor" and s >= t)
        ni = sum(1 for lab, s in records if lab == "impostor")
        fr = sum(1 for lab, s in records if lab == "genuine" and s < t)
        ng = sum(1 for lab, s in records if lab == "genuine")
        ta = ng - fr
        table.append({"threshold": t,
                      "false_accepts": fa, "impostors": ni,
                      "far": round(fa / ni, 4) if ni else None,
                      "far_cp95_upper": round(clopper_pearson_upper(fa, ni), 4) if ni else None,
                      "false_rejects": fr, "genuine": ng,
                      "frr": round(fr / ng, 4) if ng else None,
                      "precision": round(ta / (ta + fa), 4) if (ta + fa) else 1.0,
                      "recall": round(ta / ng, 4) if ng else None})
    return table


def candidate_thresholds(genuine_scores, impostor_scores):
    """The threshold rules compared in every report. min0FA and midpoint
    are reference baselines only; the margin and asymmetric rules are
    the candidates for an operating point (see voice-gate/README.md)."""
    if not genuine_scores or not impostor_scores:
        return {}
    gmin, imax = min(genuine_scores), max(impostor_scores)
    rules = {"min0FA_baseline": round(imax + 1e-4, 4),
             "midpoint_baseline": round((gmin + imax) / 2, 4)}
    # The asymmetric split is only meaningful on separated
    # distributions; on overlap it would land BELOW the worst impostor
    # and accept freely.
    if gmin > imax:
        rules["asym_0.65"] = round(imax + 0.65 * (gmin - imax), 4)
    for d in (0.05, 0.08, 0.10):
        rules[f"margin_+{d:.2f}"] = round(imax + d, 4)
    return rules


def min_dcf_threshold(genuine_scores, impostor_scores, c_fa=100.0, c_fr=1.0,
                      p_target=0.5):
    """Threshold minimizing DCF with asymmetric costs (a false accept
    costs 100x a false reject by default)."""
    cands = sorted(set(genuine_scores) | set(impostor_scores))
    best, best_v = None, None
    for t in cands:
        far = np.mean([s >= t for s in impostor_scores]) if impostor_scores else 0
        frr = np.mean([s < t for s in genuine_scores]) if genuine_scores else 0
        # NIST DCF: p_target weights the target (genuine/FRR) term,
        # (1 - p_target) the non-target (impostor/FAR) term.
        v = c_fa * (1 - p_target) * far + c_fr * p_target * frr
        if best_v is None or v < best_v:
            best, best_v = t, v
    return round(float(best), 4) if best is not None else None


def loso_far(records, rule_fn):
    """Leave-one-speaker-out false-accept check: for each impostor
    speaker, pick the threshold from all OTHER speakers' data with
    rule_fn(genuine_scores, other_impostor_scores) and count that
    speaker's clips accepted. Returns (accepted, total, per_speaker)."""
    genuine = [s for lab, sp, s in records if lab == "genuine"]
    speakers = sorted({sp for lab, sp, s in records if lab == "impostor"})
    total_acc, total, per = 0, 0, {}
    for sp in speakers:
        others = [s for lab, sp2, s in records if lab == "impostor" and sp2 != sp]
        mine = [s for lab, sp2, s in records if lab == "impostor" and sp2 == sp]
        t = rule_fn(genuine, others)
        if t is None:
            continue
        acc = sum(1 for s in mine if s >= t)
        per[sp] = {"accepted": acc, "clips": len(mine), "threshold_from_others": t}
        total_acc += acc
        total += len(mine)
    return total_acc, total, per


def cmd_report(args):
    data = json.load(open(args.scores))
    ref = args.reference
    dur = args.duration
    recs = []          # (label, speaker, score)
    genuine_by = {}    # channel/session -> [scores]
    impostor_by_cohort = {}
    for r in data["results"]:
        s = r["scores"].get(dur, {}).get(ref)
        if s is None:
            continue
        recs.append((r["label"], r["speaker"], s))
        if r["label"] == "genuine":
            genuine_by.setdefault(f"{r['channel']}|{r['language']}", []).append(s)
            genuine_by.setdefault(f"session:{r['session']}", []).append(s)
        else:
            impostor_by_cohort.setdefault(r["cohort"], []).append(s)
    pairs = [(lab, s) for lab, _, s in recs]
    genuine = [s for lab, s in pairs if lab == "genuine"]
    impostor = [s for lab, s in pairs if lab == "impostor"]
    cohort_of = {}
    for r in data["results"]:
        cohort_of[r["speaker"]] = r["cohort"]
    thresholds = [round(0.20 + 0.025 * i, 3) for i in range(17)]
    rules = candidate_thresholds(genuine, impostor)
    rules["minDCF_100to1"] = min_dcf_threshold(genuine, impostor)
    report = {
        "reference": ref, "duration": dur,
        "n_genuine": len(genuine), "n_impostor": len(impostor),
        "genuine_min": round(min(genuine), 4) if genuine else None,
        "impostor_max": round(max(impostor), 4) if impostor else None,
        "sweep": sweep(pairs, thresholds),
        "candidate_rules": rules,
        "rule_outcomes": {},
        "genuine_recall_by_channel_language": {},
        "genuine_recall_by_session": {},
        "impostor_max_by_cohort": {k: round(max(v), 4) for k, v in impostor_by_cohort.items()},
    }
    for name, t in rules.items():
        if t is None:
            continue
        row = [x for x in report["sweep"] if abs(x["threshold"] - t) < 1e-9]
        fa = sum(1 for lab, s in pairs if lab == "impostor" and s >= t)
        fr = sum(1 for lab, s in pairs if lab == "genuine" and s < t)
        report["rule_outcomes"][name] = {
            "threshold": t, "false_accepts": fa, "false_rejects": fr,
            "far_cp95_upper": round(clopper_pearson_upper(fa, len(impostor)), 4),
            "frr": round(fr / len(genuine), 4) if genuine else None}
    # Speaker-level view at the operating threshold: clips from one
    # speaker are correlated, so the honest generalization bound treats
    # each speaker as one trial (any clip accepted = speaker accepted).
    op0 = rules.get("margin_+0.08")
    if op0 is not None:
        by_speaker = {}
        for lab, sp, s in recs:
            if lab == "impostor":
                by_speaker.setdefault(sp, []).append(s)
        sp_fa = sum(1 for v in by_speaker.values() if max(v) >= op0)
        pub = {sp: v for sp, v in by_speaker.items()
               if "public" in cohort_of.get(sp, "")}
        per = {sp: v for sp, v in by_speaker.items() if sp not in pub}
        def _sp_bound(d):
            fa = sum(1 for v in d.values() if max(v) >= op0)
            return {"speakers": len(d), "speakers_accepted": fa,
                    "far_cp95_upper": round(clopper_pearson_upper(fa, len(d)), 4)
                    if d else None}
        report["speaker_level_at_margin_+0.08"] = {
            "all": _sp_bound(by_speaker),
            "personal": _sp_bound(per),
            "public": _sp_bound(pub)}
    # LOSO under the margin rule (+0.08) and the asym rule
    def margin_rule(g, i):
        return round(max(i) + 0.08, 4) if i else None
    def asym_rule(g, i):
        if not i or not g or min(g) <= max(i):
            return None  # undefined on overlapping distributions
        return round(max(i) + 0.65 * (min(g) - max(i)), 4)
    for nm, fn in (("margin_+0.08", margin_rule), ("asym_0.65", asym_rule)):
        acc, tot, per = loso_far(recs, fn)
        report.setdefault("loso", {})[nm] = {
            "held_out_accepted": acc, "held_out_clips": tot, "per_speaker": per}
    op = rules.get("margin_+0.08")
    if op is not None:
        for k, v in genuine_by.items():
            acc = sum(1 for s in v if s >= op)
            bucket = ("genuine_recall_by_session" if k.startswith("session:")
                      else "genuine_recall_by_channel_language")
            report[bucket][k] = {"clips": len(v), "accepted": acc,
                                 "recall": round(acc / len(v), 3),
                                 "wilson95": wilson_ci(acc, len(v)),
                                 "min_score": round(min(v), 4)}
    print(json.dumps(report, indent=1))
    if args.out:
        with open(args.out, "w") as f:
            json.dump(report, f, indent=1)
    return 0

# ---------------------------------------------------------------- cli

def main(argv=None):
    p = argparse.ArgumentParser(description="Local speaker verification (development track).")
    p.add_argument("--base", default=DEFAULT_BASE,
                   help="Runtime state dir (models, embeddings). Default $VOICEPRINT_HOME or ~/.voiceprint.")
    sub = p.add_subparsers(dest="cmd", required=True)

    e = sub.add_parser("enroll")
    e.add_argument("clips", nargs="+")
    e.add_argument("--out", required=True)
    e.set_defaults(fn=cmd_enroll)

    v = sub.add_parser("verify")
    v.add_argument("audio")
    v.add_argument("--reference", required=True)
    v.add_argument("--threshold", type=float, default=None,
                   help="Optional decision threshold, calibrated on YOUR "
                        "OWN evaluation manifest. If omitted, verify "
                        "outputs the similarity score only (no "
                        "ACCEPT/REJECT decision). There is deliberately "
                        "no built-in default: an operating point is "
                        "per-speaker and per-channel, never universal.")
    v.add_argument("--duration", type=float, default=None)
    v.set_defaults(fn=cmd_verify)

    ev = sub.add_parser("evaluate")
    ev.add_argument("manifest")
    ev.add_argument("--reference", action="append", required=True,
                    help="name=path.npy (repeatable)")
    ev.add_argument("--durations", default="full,5,3,2")
    ev.add_argument("--out", required=True)
    ev.set_defaults(fn=cmd_evaluate)

    rp = sub.add_parser("report")
    rp.add_argument("scores")
    rp.add_argument("--reference", required=True)
    rp.add_argument("--duration", default="full")
    rp.add_argument("--out", default=None)
    rp.set_defaults(fn=cmd_report)

    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
