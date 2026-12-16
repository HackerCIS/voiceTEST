"""Compare paired 02 captures without exporting transcripts or device identifiers.

Pass the private capture folder and the existing report folder to export().
An initial complete pair may be followed by more complete or normal-only pairs.
"""
from __future__ import annotations

import csv
import json
import math
import re
from pathlib import Path
from statistics import median

if __package__:
    from .interrupt_retest import evaluate as evaluate_overlap
    from .render_openai_report import render as openai_html
    from .render_turn_report import render as comparison_html
    from .score_turns import measure, onset
else:
    from interrupt_retest import evaluate as evaluate_overlap
    from render_openai_report import render as openai_html
    from render_turn_report import render as comparison_html
    from score_turns import measure, onset

NAMES = {"base": "기존 · 의미 감지", "candidate": "변경 · 짧은 무음 감지"}
KINDS = {"normal": "일반 응답", "pause": "이어 말하기", "backchannel": "맞장구", "interrupt": "끼어들기"}


def evaluate(data):
    """Time the browser output on the replay clock, including pre-VAD latency."""
    start, end = data["inputStart"], data["inputEnd"]
    if not 0 <= start < end < data["until"]:
        raise ValueError("Incomplete input or capture error")
    for key in ("frames", "playbackFrames"):
        if onset(sorted(set(data.get(key, [])))) is None:
            raise ValueError(f"No confirmed audio on {key}")

    if data["kind"] in ("interrupt", "backchannel"):
        result = evaluate_overlap(data)
    else:
        if data.get("error"):
            raise ValueError("Capture error")
        # Both N and P can contain several ASR items. The pause scorer requires
        # that every split was resumed, with a single reply after the last part.
        result = measure({**data, "frames": data["playbackFrames"], "kind": "pause"})
        result["kind"] = data["kind"]
        events = [(t, k) for t, k, _ in data["events"] if t >= start]
        stops = [t for t, k in events if k == "input_audio_buffer.speech_stopped"]
        decisions = [t for t, k in events if k == "voice.respond"]
        replies = [t for t, k in events if k == "response.created"]
        if len(decisions) > 1 or len(replies) > 1 or any(t < end for t in decisions + replies):
            result["verdict"] = "fail"
        if result["verdict"] == "pass" and not (stops and decisions and replies):
            raise ValueError("Missing turn events")
        latency = result["latencyMs"]
        result["vadMs"] = stops[-1] - end if stops else None
        result["waitMs"] = decisions[0] - stops[-1] if decisions and stops else None
        result["firstAudioMs"] = end + latency - decisions[0] if decisions and latency is not None else None
        result["respondCount"] = len(decisions)
        result["replyCount"] = len(replies)
        result["resumeCount"] = sum(k == "voice.resume" for _, k in events)
        result["joinedCount"] = result["userMessages"] - 1 if result.get("joined") else 0
    if result["verdict"] == "uncertain":
        raise ValueError("Unconfirmed overlap or ambiguous turn")
    return result


def load_pairs(folder: Path, cases: list, candidate: str):
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", candidate) or candidate == "base":
        raise ValueError("Invalid candidate directory prefix")
    expected = {c["id"] for c in cases}
    normal = {c["id"] for c in cases if c["kind"] == "normal"}
    if (not normal or len(expected) != len(cases)
            or any(c["kind"] not in KINDS or not re.fullmatch(r"[A-Za-z0-9_]+", c["id"]) for c in cases)):
        raise ValueError("Invalid case manifest")
    labels = {"base": "base", "candidate": candidate}
    runs = set()
    for path in folder.iterdir():
        if path.is_dir() and (match := re.fullmatch(rf"(?:base|{re.escape(candidate)})([1-9][0-9]*)", path.name)):
            runs.add(int(match[1]))
    if not runs or sorted(runs) != list(range(1, len(runs) + 1)):
        raise ValueError("Missing paired runs")

    rows = []
    configurations = {}
    for run in sorted(runs):
        paths = {key: folder / f"{label}{run}" for key, label in labels.items()}
        ids = [{p.stem.removeprefix("openai_realtime-") for p in path.glob("openai_realtime-*.json")}
               for path in paths.values()]
        if ids[0] != ids[1] or not (ids[0] == expected or (run > 1 and ids[0] == normal)):
            raise ValueError(f"Incomplete or mismatched pair {run}")
        for case in cases:
            if case["id"] not in ids[0]:
                continue
            for key, path in paths.items():
                data = json.loads((path / f'openai_realtime-{case["id"]}.json').read_text())
                profile = "adaptive" if key == "base" else "adaptive_server"
                if (data["mode"] != "openai_realtime" or data["profile"] != profile
                        or data["quickInterrupt"] is not True or data["kind"] != case["kind"]
                        or data["id"] != case["id"]):
                    raise ValueError(f'Unexpected configuration: {key}{run} {case["id"]}')
                # A profile name alone doesn't distinguish experiments run with
                # different server-side settings. Never pool those measurements.
                model = data.get("model"), data.get("reasoningEffort")
                if (configurations.setdefault("model", model) != model
                        or configurations.setdefault(key, data.get("vad")) != data.get("vad")):
                    raise ValueError(f'Inconsistent session configuration: {key}{run} {case["id"]}')
                try:
                    row = evaluate(data)
                except (ValueError, KeyError) as exc:
                    raise ValueError(f'{key}{run} {case["id"]}: {exc}') from exc
                rows.append(dict(row, run=run, variant=key))
    return rows


def describe(row):
    label = "통과" if row["verdict"] == "pass" else "실패"
    if row["kind"] == "interrupt":
        label += f' · 재생 중단 {row["stopMs"]} ms · 수신 중단 {row["remoteMs"]} ms'
    elif row["kind"] in ("normal", "pause"):
        value = row["latencyMs"]
        label += f" · 응답 {value} ms" if value is not None else " · 응답 없음"
        if row.get("joined"):
            label += f' · 전사 {row["userMessages"]}개를 한 번에 처리'
    return f'{row["run"]}회차 · {label}'


def summarize(rows, cases, selected="base"):
    if not rows or selected not in NAMES:
        raise ValueError("Expected results and a valid selection")
    variants, details = [], []
    for key, name in NAMES.items():
        group = [r for r in rows if r["variant"] == key]
        normal = [r for r in group if r["kind"] == "normal"]
        times = sorted(r["latencyMs"] for r in normal if r["latencyMs"] is not None)
        stops = [r["stopMs"] for r in group if r["kind"] == "interrupt" and r["stopMs"] is not None]
        if not times or not stops:
            raise ValueError(f"No timing samples for {key}")

        def ratio(kind):
            items = [r for r in group if r["kind"] == kind]
            return [sum(r["verdict"] == "pass" for r in items), len(items)]

        fast = sum(r["verdict"] == "pass" and 0 <= r["latencyMs"] <= 2000 for r in normal)
        variants.append(dict(name=name, n=len(group), selected=key == selected, medianMs=median(times),
                             p90Ms=times[math.ceil(0.9 * len(times)) - 1], stopMs=median(stops),
                             under2=[fast, len(normal)], pause=ratio("pause"),
                             backchannel=ratio("backchannel"), interrupt=ratio("interrupt")))
    for case in cases:
        cells = ["\n".join(describe(r) for r in rows if r["variant"] == key and r["id"] == case["id"])
                 for key in NAMES]
        details.append(dict(name=KINDS[case["kind"]] + " · " + case["label"], values=cells))
    return dict(title="02 일반 응답 속도 재시험", intro="", variants=variants, cases=details, notes=[])


def export(folder: Path, output: Path, candidate: str, notes: dict):
    """Attach only the speed results. Validate and render both documents before writing."""
    reports = [("openai-turns", openai_html), ("comparison", comparison_html)]
    cases = json.loads((output / "openai-turns.json").read_text())["cases"]
    rows = load_pairs(folder, cases, candidate)
    section = summarize(rows, cases, notes["selected"])
    section.update(intro=notes["intro"], notes=notes["notes"])
    updates = {}
    for name, render in reports:
        path = output / (name + ".json")
        data = json.loads(path.read_text())
        data["speedRetest"] = section
        updates[path] = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
        updates[path.with_suffix(".html")] = render(data)
    for path, content in updates.items():
        path.write_text(content, encoding="utf-8")
    with (output / "speed-retest.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(["설정", "회차", "사례 ID", "유형", "판정", "응답(ms)", "발화 끝→최종 종료 감지(ms)",
                         "최종 종료 감지→응답 요청(ms)", "응답 요청→첫 출력(ms)", "사용자 전사 수", "이어 말하기 감지 수",
                         "합쳐진 추가 전사 수", "응답 요청 수", "생성 수", "재생 중단(ms)", "수신 중단(ms)",
                         "중단 결정(ms)", "후속 응답(ms)"])
        for r in rows:
            writer.writerow([NAMES[r["variant"]], r["run"], r["id"], KINDS[r["kind"]],
                             "통과" if r["verdict"] == "pass" else "실패",
                             *(r.get(k) for k in ("latencyMs", "vadMs", "waitMs", "firstAudioMs",
                                "userMessages", "resumeCount", "joinedCount", "respondCount", "replyCount",
                                "stopMs", "remoteMs", "decisionMs", "nextAudioMs"))])
    return section
