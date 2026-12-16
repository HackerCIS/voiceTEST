"""Local, transcript-free timing candidates for split stereo calls (all times in ms).

Requires ffmpeg/ffprobe and optional packages, installed in the analysis environment:
    pip install numpy onnxruntime
    pip install --no-deps silero-vad==6.3
    python scripts/call_timing.py input.ogg --human-channel 0 > timing.json

The AI channel must contain clean playback separated by silence. An overlap alone
doesn't reveal intent, what the model heard, or why its playback stopped.
"""
from __future__ import annotations

import argparse
import json
import math
import subprocess
from importlib.metadata import distribution
from pathlib import Path
from statistics import median

Span = tuple[int, int]
WINDOW_MS = 8000
EDGE_MS = 250


def _spans(mask, step: int, bridge: int, minimum: int) -> list[Span]:
    """Combine short internal gaps and reject isolated clicks."""
    spans = []
    start = end = None
    for index, active in enumerate(mask):
        if not active:
            continue
        time = index * step
        if start is None or time - end > bridge:
            if start is not None and end - start >= minimum:
                spans.append((start, end))
            start = time
        end = time + step
    if start is not None and end - start >= minimum:
        spans.append((start, end))
    return spans


def _human_vad(samples):
    """Silero 6.3 sequence model. 32 ms frames with 4 ms of preceding context."""
    import numpy as np
    import onnxruntime as ort

    model = distribution("silero-vad").locate_file("silero_vad/data/silero_vad_16k_sequence.onnx")
    options = ort.SessionOptions()
    options.intra_op_num_threads = options.inter_op_num_threads = 1
    session = ort.InferenceSession(str(model), options, providers=["CPUExecutionProvider"])
    padded = np.pad(samples, (64, -len(samples) % 512))
    frames = np.lib.stride_tricks.sliding_window_view(padded, 576)[::512]
    h = c = np.zeros((1, 1, 128), np.float32)
    for i in range(0, len(frames), 128):
        scores, h, c = session.run(None, {"input": frames[i:i + 128], "h": h, "c": c})
        yield from scores > 0.5


def detect(path: Path, channel: int):
    import numpy as np

    source = str(path.resolve())
    channels = subprocess.check_output([
        "ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
        "stream=channels", "-of", "csv=p=0", source,
    ])
    if channels.strip() != b"2":
        raise ValueError("Expected a stereo recording with one speaker per channel")
    pcm = subprocess.check_output([
        "ffmpeg", "-nostdin", "-v", "error", "-i", source, "-map", "0:a:0",
        "-ar", "16000", "-f", "f32le", "-",
    ])
    samples = np.frombuffer(pcm, "<f4").reshape(-1, 2)
    if len(samples) < 16000:
        raise ValueError("Recording is shorter than one second")
    rms2 = (samples[:len(samples) // 160 * 160].reshape(-1, 160, 2) ** 2).mean(axis=1)
    db = 10 * np.log10(np.maximum(rms2, 1e-12))
    ai = _spans(db[:, 1 - channel] >= -48, 10, 600, 100)

    # Trim VAD hangover using the envelope. Use a bounded, speaker-relative
    # gate because the near-end levels of telephone recordings vary widely.
    levels = db[:, channel]
    gate = float(np.clip(np.percentile(levels, 99.9) - 25, -54, -42))
    human = []
    for start, end in _spans(_human_vad(samples[:, channel]), 32, 224, 128):
        first = max(0, start // 10 - 10)
        loud = np.flatnonzero(levels[first:end // 10] >= gate) + first
        if len(loud) >= 8:
            human.append((int(loud[0]) * 10, int(loud[-1] + 1) * 10))
    return human, ai, round(len(samples) / 16), round(gate, 2)


def analyze(human: list[Span], ai: list[Span], duration_ms: int) -> dict:
    """Find acoustic transitions. Give each AI onset at most one human endpoint."""
    responses, overlaps, resumptions = [], [], []
    for i, (start, end) in enumerate(ai):
        prev = next((h for h in reversed(human) if h[0] <= start), None)
        if not prev or (i and prev[1] <= ai[i - 1][0]):
            continue  # Greeting or another AI utterance without new human speech.
        gap = start - prev[1]
        if gap < 0 or (i and prev[0] < ai[i - 1][1]):
            status = "overlap"
        elif gap > WINDOW_MS:
            status = "late"
        elif gap < EDGE_MS or any(start < s < start + EDGE_MS for s, _ in human):
            status = "near_simultaneous"
        elif end - start < 1000:
            status = "short_ai"
        else:
            status = "clean"
        responses.append({"human": prev, "ai": (start, end), "gap_ms": gap, "status": status})

    for i, (start, end) in enumerate(human):
        active = [(a, b) for a, b in ai if a < end and b > start]
        for a, b in active:
            if abs(start - a) < EDGE_MS or min(end, b) - max(start, a) < EDGE_MS:
                kind = "edge"
            elif start < a:
                kind = "ai_during_human"
            elif end - start <= 600:
                kind = "brief_human"
            elif end - start >= 1000:
                kind = "sustained_human"
            else:
                kind = "intermediate_human"
            overlaps.append({
                "human": (start, end), "ai": (a, b), "kind": kind,
                "overlap_ms": min(end, b) - max(start, a),
                "ai_end_from_human_start_ms": b - start, "ai_tail_ms": b - end,
            })
        if active or i + 1 == len(human):
            continue
        s, e = human[i + 1]
        if 350 <= s - end <= 2500 and min(end - start, e - s) >= 300:
            if any(end <= a and b <= s for a, b in ai):
                continue  # A whole AI reply fits between these two utterances.
            onset = next((a for a, _ in ai if end <= a < e), None)
            resumptions.append({
                "before": (start, end), "after": (s, e), "pause_ms": s - end,
                "ai_start_ms": onset, "ai_from_restart_ms": None if onset is None else onset - s,
            })

    gaps = sorted(row["gap_ms"] for row in responses if row["status"] == "clean")
    # A last human segment can be right-censored. Do not count open-ended
    # silences as either fast or slow replies.
    quiet_ai = [(s, e) for s, e in zip([0] + [b for _, b in ai], [a for a, _ in ai] + [duration_ms])
                if e - s >= 30000]
    return {
        "duration_ms": duration_ms, "human": human, "ai": ai,
        "clean_n": len(gaps), "median_ms": median(gaps) if gaps else None,
        "p95_ms": gaps[math.ceil(0.95 * len(gaps)) - 1] if gaps else None,
        "responses": responses, "overlaps": overlaps,
        "resumptions": resumptions, "quiet_ai_30s": quiet_ai,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recording", type=Path)
    parser.add_argument("--human-channel", type=int, choices=(0, 1), required=True, help="0 = left, 1 = right")
    args = parser.parse_args()
    human, ai, duration_ms, gate = detect(args.recording, args.human_channel)
    result = analyze(human, ai, duration_ms)
    result.update(human_channel=args.human_channel, human_gate_dbfs=gate)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
