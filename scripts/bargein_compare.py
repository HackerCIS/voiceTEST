"""Compare turn-taking across browser modes, including MAGO with barge-in.

Usage: python scripts/bargein_compare.py private-directory output/voice-benchmark
The first folder holds trials.json and one folder of turn_benchmark.cjs captures per
setting and run: el1, el2, hy1, oa1, epd1, bi1, bi081, bi261, ... oa01 and oa02 hold mode 02
before its backchannel fix. short.json lists the extra one-word cases replayed in oa01, oa1 and
oa2. Only timings and verdicts are exported to bargein-comparison.csv. Omit the first argument
to rebuild the HTML.
"""
from __future__ import annotations

import csv
import json
import re
import sys
from html import escape
from pathlib import Path
from statistics import median

if __package__:
    from .score_turns import QUIET_MS, measure, onset
else:
    from score_turns import QUIET_MS, measure, onset

HERE = Path(__file__).resolve().parent
NAME = "bargein-comparison"
SETTINGS = {
    "oa": ("openai_realtime", "02 OpenAI 최적화", "맞장구 개선 후 · 빠른 중단"),
    "oa0": ("openai_realtime", "02 맞장구 개선 전", "짧은 무음 감지 · 빠른 중단"),
    "el": ("elevenlabs", "01 ElevenLabs", "등록된 에이전트 설정"),
    "hy": ("hybrid", "03 ElevenLabs + OpenAI", "등록된 에이전트 설정"),
    "bi": ("sohri", "09 MAGO 끼어들기", "Conformer · 종료 무음 1.5초"),
    "bi08": ("sohri", "09 MAGO 끼어들기 · 0.8초", "Conformer · 종료 무음 0.8초"),
    "bi26": ("sohri", "09 MAGO 끼어들기 · 2.6초", "Conformer · 종료 무음 2.6초"),
    "epd": ("sohri", "09 MAGO 기존", "EPD 반이중 · 종료 무음 1.5초"),
}
END_SILENCE = {"bi08": 0.8, "bi26": 2.6}  # Compared on normal and pause cases only.
KINDS = {"normal": "일반 응답", "pause": "이어 말하기", "backchannel": "맞장구", "interrupt": "끼어들기"}
SHORT = {"backchannel": "맞장구 추가", "interrupt": "짧은 요청 추가"}  # Mode 02 only.
SHORT_RUNS = [("oa0", 1), ("oa", 1), ("oa", 2)]
FIELDS = ("설정", "회차", "사례 ID", "유형", "사례", "판정", "응답(ms)", "재생 중단(ms)",
          "말이 끝난 뒤 다음 응답(ms)", "사용자 전사 수", "말 끝나기 전 답변 생성",
          "MAGO 발화 감지(ms)", "MAGO 전사 확정(ms)", "낮추기 시작(ms)", "일시정지 길이(ms)")


def audible(data: dict) -> list[int]:
    """AI audio, counting a pause under QUIET_MS at the user's onset as still talking."""
    start = data["inputStart"]
    frames = set(data.get("playbackFrames") or data["frames"])
    before = max((t for t in frames if t <= start), default=None)
    after = min((t for t in frames if t > start), default=None)
    if before is not None and after is not None and after - before < QUIET_MS:
        frames.add(start)
    return sorted(frames)


def interruption(data: dict) -> dict:
    """Did the AI drop its answer, transcribe the new request and answer that instead?

    Speed is reported separately, so a slow stop is not confused with no stop.
    """
    start, end = data["inputStart"], data["inputEnd"]
    frames = audible(data)
    events = [(t, name, value) for t, name, value in data["events"] if t >= start]
    users = [t for t, role, _ in data["messages"] if role == "user" and t >= start]
    names = {name for _, name, _ in events}
    cancelled = bool(names & {"sohri.tts_stream_aborted", "output_audio_buffer.cleared"}) or any(
        name == "response.done" and value == "cancelled" for _, name, value in events)
    # Without provider events (ElevenLabs), the reply starts at the first audio after the user.
    reply = next((t for t, name, _ in events if name == "response.created"), None)
    if reply is None:
        listening = [t for t, name, value in events if name == "badge" and value == "듣는 중"]
        reply = next((t for t in frames if t >= end), data["until"])
        cancelled = any(t < end for t in listening)
    last = onset([t for t in frames if t < reply], trailing=True)
    resumed = onset([t for t in frames if t >= reply])
    if last is None or not any(start - 140 <= t <= start + 40 for t in frames):
        return {"verdict": "uncertain"}  # The AI was not audibly talking at the onset.
    quiet = (resumed or data["until"]) - last >= QUIET_MS
    accepted = cancelled and quiet and bool(users) and resumed is not None
    return {
        "verdict": "pass" if accepted else "fail",
        "stopMs": last - start if cancelled and quiet else None,
        "nextAudioMs": resumed - end if accepted else None,
        "userMessages": len(users),
    }


def yielding(data: dict) -> tuple[int | None, int | None]:
    """When mode 02 lowered its voice, and how long it paused before resuming."""
    def first(name):
        return next((t for t, key, _ in data["events"] if key == name and t >= data["inputStart"]), None)

    softened, paused, ignored = first("voice.soften"), first("voice.pause"), first("voice.ignore")
    return (softened - data["inputStart"] if softened else None,
            ignored - paused if paused and ignored and ignored > paused else None)


def evaluate(data: dict) -> dict:
    if data.get("error"):
        return {"verdict": "uncertain"}
    if data["kind"] == "interrupt":
        return interruption(data)
    if data["kind"] == "backchannel":
        # A paused answer resumes where it stopped, so it ends that much after the server's.
        late = yielding(data)[1] or 0
        events = [[t + late if name == "output_audio_buffer.stopped" else t, name, value]
                  for t, name, value in data["events"]]
        return measure({**data, "events": events, "frames": audible(data)})
    # Mode 02 can split any utterance into several items and still give one reply.
    return measure({**data, "kind": "pause", "frames": data.get("playbackFrames") or data["frames"]})


def mago_steps(data: dict) -> tuple[int | None, int | None]:
    """Onset to MAGO's speech decision while talking, and speech end to final transcript."""
    def first(name):
        return next((t for t, key, _ in data["events"] if key == name and t >= data["inputStart"]), None)

    heard, final = first("sohri.speech_candidate"), first("conversation.item.input_audio_transcription.completed")
    if data["mode"] != "sohri":
        return None, None
    return (heard - data["inputStart"] if heard and data["kind"] == "interrupt" else None,
            final - data["inputEnd"] if final and data["kind"] == "normal" else None)


def collect(folder: Path) -> list[dict]:
    def trials(name):
        return json.loads((folder / name).read_text(encoding="utf-8"))

    main, short = trials("trials.json"), trials("short.json")
    jobs = [(key, run, trial, KINDS) for key in SETTINGS for run in (1, 2) for trial in main
            if key not in END_SILENCE or trial["kind"] in ("normal", "pause")]
    jobs += [(key, run, trial, SHORT) for key, run in SHORT_RUNS for trial in short]
    rows = []
    for key, run, trial, labels in jobs:
        mode, name, _ = SETTINGS[key]
        path = folder / f"{key}{run}" / f'{mode}-{trial["id"]}.json'
        data = json.loads(path.read_text(encoding="utf-8"))
        if mode == "sohri" and (data["sohriInput"] != ("epd" if key == "epd" else "barge_in")
                                or data["endSilence"] != END_SILENCE.get(key, 1.5)):
            raise ValueError(f"Unexpected setting: {path}")
        result = evaluate(data)
        if result["verdict"] == "uncertain":
            raise ValueError(f"Unconfirmed overlap or incomplete capture: {path}")
        values = (name, run, trial["id"], labels[trial["kind"]], trial["label"],
                  "통과" if result["verdict"] == "pass" else "실패", result.get("latencyMs"),
                  result.get("stopMs"), result.get("nextAudioMs"), result.get("userMessages"),
                  int(bool(result.get("earlyCommit"))), *mago_steps(data), *yielding(data))
        rows.append(dict(zip(FIELDS, ("" if v is None else str(v) for v in values), strict=True)))
    return rows


def summarize(rows: list[dict]) -> dict:
    """Latency of an early reply is not a fast reply, so only passes enter the medians."""
    result = {}
    for _, name, _ in SETTINGS.values():
        group = [r for r in rows if r["설정"] == name]
        item = {}
        for kind, label in KINDS.items():
            sample = [r for r in group if r["유형"] == label]
            item[kind] = (sum(r["판정"] == "통과" for r in sample), len(sample))
        times = [int(r["응답(ms)"]) for r in group if r["유형"] == KINDS["normal"] and r["판정"] == "통과"]
        stops = [int(r["재생 중단(ms)"]) for r in group if r["유형"] == KINDS["interrupt"] and r["재생 중단(ms)"]]
        nexts = [int(r["말이 끝난 뒤 다음 응답(ms)"]) for r in group if r["말이 끝난 뒤 다음 응답(ms)"]]
        def column(key):
            return sorted(int(r[key]) for r in group if r[key])

        result[name] = {**item, "heard": column("MAGO 발화 감지(ms)"), "final": column("MAGO 전사 확정(ms)"), "ms": median(times) if times else None, "times": sorted(times),
                        "stop": median(stops) if stops else None, "stops": sorted(stops),
                        "next": median(nexts) if nexts else None}
    return result


def seconds(ms) -> str:
    return "—" if ms is None else f"{float(ms) / 1000:.2f}초"


def matrix(summary: dict) -> str:
    lines = []
    for key, (_, name, note) in SETTINGS.items():
        item = summary[name]
        cells = []
        for kind in ("pause", "backchannel", "interrupt"):
            done, total = item[kind]
            tone = "zero" if not done else "all" if done == total else "some"
            value = f'<span class="ratio {tone}">{done}<span class="den"> / {total}</span></span>' if total else "시험 안 함"
            cells.append(f'<td data-label="{KINDS[kind]}">{value}</td>')
        lines.append(f'''<tr class="{'feature' if key == 'bi' else 'ordinary'}"><th scope="row"><b>{escape(name)}</b><small>{escape(note)}</small></th>
<td data-label="일반 응답"><div class="speed"><span class="track"><i style="width:{min(100, item["ms"] / 60):.1f}%"></i></span><b>{seconds(item["ms"])}</b></div></td>
{"".join(cells)}<td data-label="멈추기까지">{seconds(item["stop"])}</td></tr>''')
    return "".join(lines)


def details(rows: list[dict]) -> str:
    """Two runs of every case, side by side. An early reply shows a negative time."""
    names = [name for key, (_, name, _) in SETTINGS.items() if key != "oa0"]
    lines = []
    for label in KINDS.values():
        lines.append(f'<tr class="group"><th colspan="{len(names) + 1}" scope="colgroup">{label}</th></tr>')
        cases = dict.fromkeys((r["사례 ID"], r["사례"]) for r in rows if r["유형"] == label)
        for case, title in cases:
            cells = []
            for name in names:
                parts = []
                for r in rows:
                    if (r["설정"], r["사례 ID"]) != (name, case):
                        continue
                    ok = r["판정"] == "통과"
                    if label == KINDS["backchannel"]:
                        text = "계속 말함" if ok else "끊기거나 따로 답함"
                    elif label == KINDS["interrupt"]:
                        text = seconds(r["재생 중단(ms)"]) if ok else "안 멈춤" if not r["재생 중단(ms)"] else "멈춤 · 답 없음"
                    else:
                        text = seconds(r["응답(ms)"] or None) if ok else "먼저 답함" if r["말 끝나기 전 답변 생성"] == "1" else "실패"
                    parts.append(text if ok else f"<em>{text}</em>")
                cells.append(f'<td data-label="{escape(name)}">{"<br>".join(parts) or "—"}</td>')
            lines.append(f'<tr><th scope="row">{escape(title)}</th>{"".join(cells)}</tr>')
    return "".join(lines)


def short_cases(rows: list[dict]) -> dict:
    """Mode 02 before and after its fix, on acknowledgements and requests of equal length."""
    params = {}
    for key in ("oa0", "oa"):
        group = [r for r in rows if r["설정"] == SETTINGS[key][1]]
        said, asked = ([r for r in group if r["유형"] == SHORT[kind]] for kind in ("backchannel", "interrupt"))
        kept = [r for r in said if r["판정"] == "통과"]
        pauses = [int(r["일시정지 길이(ms)"]) for r in kept if r["일시정지 길이(ms)"]]
        stops = [int(r["재생 중단(ms)"]) for r in asked if r["판정"] == "통과"]
        nexts = [int(r["말이 끝난 뒤 다음 응답(ms)"]) for r in asked if r["판정"] == "통과"]
        params.update({
            f"{key}_short_kept": f"{len(kept)}/{len(said)}", f"{key}_short_steady": str(len(kept) - len(pauses)),
            f"{key}_short_paused": str(len(pauses)), f"{key}_short_pause": seconds(median(pauses) if pauses else None),
            f"{key}_short_asked": f"{len(stops)}/{len(asked)}", f"{key}_short_stop": seconds(median(stops) if stops else None),
            f"{key}_short_next": seconds(median(nexts) if nexts else None),
        })
    return params


def render(rows: list[dict]) -> str:
    # The numbers follow the CSV, but the template's prose describes the 2026-12-29 study.
    summary = summarize(rows)
    template = (HERE / "bargein_report.html.in").read_text(encoding="utf-8")
    style = re.search(r"<style>.*?</style>", (HERE / "final_report.html.in").read_text(encoding="utf-8"), re.S)[0]
    params = {"trials": len(rows), "style": style, "matrix": matrix(summary), "details": details(rows),
              "heads": "".join(f"<th>{escape(name)}</th>" for key, (_, name, _) in SETTINGS.items() if key != "oa0"),
              **short_cases(rows)}
    for key, (_, name, _) in SETTINGS.items():
        item = summary[name]
        params.update({f"{key}_ms": seconds(item["ms"]), f"{key}_stop": seconds(item["stop"]),
                       f"{key}_next": seconds(item["next"])})
        params.update({f"{key}_{kind}": "{}/{}".format(*item[kind]) for kind in KINDS})
        for part in ("stops", "heard", "final"):
            if item[part]:
                params[f"{key}_{part}"] = f"{item[part][0] / 1000:.2f}~{seconds(item[part][-1])}"
    return re.sub(r"@@(\w+)@@", lambda m: str(params[m[1]]), template)


def main():
    args = [Path(a) for a in sys.argv[1:]]
    if not 1 <= len(args) <= 2:
        raise SystemExit(__doc__)
    output = args[-1]
    source = output / f"{NAME}.csv"
    if len(args) == 2:
        rows = collect(args[0])
        with source.open("w", encoding="utf-8-sig", newline="") as target:
            writer = csv.DictWriter(target, FIELDS, lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
    with source.open(encoding="utf-8-sig", newline="") as target:
        rows = list(csv.DictReader(target))
    (output / f"{NAME}.html").write_text(render(rows), encoding="utf-8")
    for name, item in summarize(rows).items():
        print(name, item)


if __name__ == "__main__":
    main()
