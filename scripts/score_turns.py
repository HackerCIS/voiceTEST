"""Extract acoustic timing and provisional verdicts from turn_benchmark.cjs.

No transcript text, provider payloads or audio samples go into the output.
Manually check short pauses, partial recognition and intentional cancellations.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

STOP_MS = 1000
REPLY_MS = 10000
CONTINUE_MS = 600
QUIET_MS = 420


def onset(active: list[int], *, trailing: bool = False) -> int | None:
    """First or last edge of 12 above-threshold quanta within 70 ms at 48 kHz."""
    if trailing:
        windows = zip(reversed(active[:-11]), reversed(active))
        return next((end for start, end in windows if end - start <= 70), None)
    return next((start for start, end in zip(active, active[11:]) if end - start <= 70), None)


def initial_stop(active: list[int], origin: int) -> int | None:
    """First >=420 ms break near the injected onset. Speech pauses need confirmation."""
    for current, following in zip(active, active[1:]):
        if current >= origin - 100 and following - current >= QUIET_MS:
            return current - origin
    return active[-1] - origin if active else None


def ignored_backchannel(frames: list[int], events: list[tuple[int, str]], end: int, until: int) -> bool:
    """An ignore decision alone doesn't prove the original answer kept playing."""
    stopped = next((t for t, name in events if name == "output_audio_buffer.stopped"), None)
    if stopped is None or stopped < end + CONTINUE_MS:
        return False
    # response.done is generation completion, not the end of remote playback.
    # Allow pauses inside the answer, but don't count a later burst as continuation.
    return (
        until - max(stopped, frames[-1]) >= QUIET_MS
        and onset([t for t in frames if end + CONTINUE_MS <= t <= stopped + QUIET_MS]) is not None
        and onset([t for t in frames if t > stopped + QUIET_MS]) is None
    )


def measure(d: dict) -> dict:
    start, end = d["inputStart"], d["inputEnd"]
    # An SDK can expose the same remote sound on two PeerConnections.
    frames = sorted(set(d["frames"]))
    events = [(t, name) for t, name, _ in d["events"] if t >= start]
    users = [t for t, role, _ in d["messages"] if role == "user" and t >= start]
    cancelled = any(name in ("output_audio_buffer.cleared", "sohri.tts_stream_aborted") for _, name in events)
    decisions = {name for _, name in events} & {"voice.ignore", "voice.interrupt", "voice.respond"}
    manual_overlap = bool(decisions) and d["kind"] in ("backchannel", "interrupt")
    # Apply the same audio-edge rule to both the built-in and local profiles.
    traced_overlap = manual_overlap or (bool(d.get("profile")) and d["kind"] in ("backchannel", "interrupt"))
    if traced_overlap:
        # The first answer is already audible. Its transcript can finish after
        # the user's caption. Only a new generation/playout proves a second reply.
        # Playback may restart briefly after a clear. Include that tail in
        # the original answer until a new generation actually starts.
        reply_start = next((t for t, name in events if name == "response.created"), None)
        if reply_start is None:
            reply_start = next((t for t, name in events if name == "output_audio_buffer.started"), None)
        extra_reply = reply_start is not None
        cancelled = cancelled or any(
            t >= start and name == "response.done" and status == "cancelled"
            for t, name, status in d["events"]
        )
    else:
        extra_reply = bool(users) and any(t > users[0] and role == "agent" for t, role, _ in d["messages"])
    early = any(t < end and name == "response.created" for t, name in events)
    first = onset(frames)
    result = {
        "id": d["id"], "mode": d["mode"], "kind": d["kind"], "verdict": "uncertain",
        "latencyMs": None, "stopMs": None, "userMessages": len(users),
        "audioDuringInput": any(start <= t <= end for t in frames),
        "earlyCommit": early, "cancelEvent": cancelled, "extraReply": extra_reply,
        "overlapOffsetMs": None, "nextAudioMs": None,
    }
    if d.get("error"):
        return result
    if d["kind"] in ("normal", "pause"):
        if first is None:
            if d["until"] - end > REPLY_MS:
                result["verdict"] = "fail"
            return result
        result["latencyMs"] = first - end
        if early or not 0 <= first - end <= REPLY_MS:
            result["verdict"] = "fail"
        elif len(users) == 1:
            result["verdict"] = "pass"
        elif d["kind"] == "pause" and len(users) >= 2:
            # Distinguish one conversational reply from one API audio item.
            # Require both parts to be captured and no premature response.
            names = [name for _, name in events]
            if (names.count("voice.resume") == len(users) - 1
                    and names.count("voice.respond") == names.count("response.created") == 1
                    and ("voice.wait" in names or names.count("input_audio_buffer.speech_stopped") == len(users))
                    and all(t >= end for t, name in events if name == "voice.respond")):
                result["joined"] = True
                result["verdict"] = "pass"
        return result

    if first is None or first >= start or not any(start - 140 <= t <= start + 40 for t in frames):
        return result  # No confirmed overlap with voiced AI audio.
    result["overlapOffsetMs"] = start - first
    if traced_overlap:
        if d["kind"] == "backchannel":
            if cancelled or extra_reply:
                result["verdict"] = "fail"
            elif (decisions == {"voice.ignore"} and result["audioDuringInput"]
                  and ignored_backchannel(frames, events, end, d["until"])):
                result["verdict"] = "pass"
            if not cancelled:
                return result

        # A mid-sentence pause is not a stop. Locate the original answer's
        # last voiced window before a confirmed follow-up, ignoring single clicks.
        boundary = reply_start if reply_start is not None else d["until"]
        last = onset([t for t in frames if t < boundary], trailing=True)
        resumed = onset([t for t in frames if t >= boundary])
        if last is None or (resumed or d["until"]) - last < QUIET_MS:
            return result
        gap = last - start
        takeover = cancelled
    else:
        gap = initial_stop(frames, start)
        if gap is None:
            return result
        # SDKs without explicit cancellation can expose a listening transition.
        listening = any(start <= t <= start + 1800 and name == "badge" and label == "듣는 중"
                        for t, name, label in d["events"])
        resumed = onset([t for t in frames if t > start + gap + 400])
        takeover = cancelled or (listening and bool(users) and resumed is not None and resumed >= end)
    if gap < 0:
        return result
    if gap <= STOP_MS and takeover:
        result["stopMs"] = gap
        if resumed is not None:
            result["nextAudioMs"] = resumed - end
    if d["kind"] == "interrupt":
        if gap > STOP_MS:
            result["verdict"] = "fail"
        elif takeover and users and (resumed is None or resumed >= end):
            result["verdict"] = "pass"
    elif d["kind"] == "backchannel":
        if takeover or extra_reply:
            result["verdict"] = "fail"
        elif not users and onset([t for t in frames if t >= end + CONTINUE_MS]) is not None:
            result["verdict"] = "pass"
    else:
        raise ValueError("Unknown interaction kind")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    print(json.dumps([measure(json.loads(p.read_text())) for p in sorted(args.directory.glob("*.json"))],
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
