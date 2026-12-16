"""Score paired mode 02 recordings on the WebRTC input and browser output.

Usage: python scripts/interrupt_retest.py private-directory output/voice-benchmark
The first folder contains base1, quick1, base2, quick2, ... with the same
approved scenarios. Do not put raw captures in the public report directory.
"""
import argparse
import csv
import json
from pathlib import Path
from statistics import median

if __package__:
    from .score_turns import measure, onset
    from .render_openai_report import render as openai_html
    from .render_turn_report import render as comparison_html
else:
    from score_turns import measure, onset
    from render_openai_report import render as openai_html
    from render_turn_report import render as comparison_html


def evaluate(data):
    """Use actual post-gain audio, never the mute request time, as the playback edge."""
    remote = measure(data)
    local = measure({**data, "frames": data["playbackFrames"]})
    origin = data["inputStart"]
    events = [(t, name) for t, name, _ in data["events"] if t >= origin]

    def offset(name):
        return next((t - origin for t, k in events if k == name), None)

    def edge(key):
        boundary = next((t for t, k in events if k == "response.created"), data["until"])
        end = onset(sorted(set(t for t in data[key] if t < boundary)), trailing=True)
        return None if end is None else end - origin

    status = local["verdict"]
    is_stop = data["kind"] == "interrupt"
    if local["overlapOffsetMs"] is None or remote["overlapOffsetMs"] is None or data.get("error"):
        status = "uncertain"
    elif not is_stop:
        # A brief local dropout is a failure too, even if the server finished.
        if remote["verdict"] == "fail" or offset("voice.interrupt") is not None:
            status = "fail"
        elif remote["verdict"] == "uncertain":
            status = "uncertain"
        elif onset(sorted(set(data["frames"]) - set(data["playbackFrames"]))) is not None:
            status = "fail"
    elif status == "pass":
        # A cut without a transcribed request and an audible next reply is not a handoff.
        if (not local["cancelEvent"] or not local["userMessages"]
                or local["nextAudioMs"] is None or remote["nextAudioMs"] is None):
            status = "fail"
    return {
        "id": data["id"], "kind": data["kind"], "verdict": status,
        "stopMs": edge("playbackFrames") if is_stop else None,
        "remoteMs": edge("frames") if is_stop else None,
        "decisionMs": offset("voice.interrupt"), "clearMs": offset("output_audio_buffer.cleared"),
        "nextAudioMs": local["nextAudioMs"], "offsetMs": local["overlapOffsetMs"],
        "cancelled": local["cancelEvent"], "userMessages": local["userMessages"],
    }


def load_pairs(folder, cases):
    rows = []
    for run in range(1, 100):
        if not any((folder / f"{label}{run}").is_dir() for label in ("base", "quick")):
            break
        for case in cases:
            for key in ("base", "quick"):
                path = folder / f"{key}{run}" / f'openai_realtime-{case["id"]}.json'
                data = json.loads(path.read_text())
                if (data["profile"] != "adaptive" or data["quickInterrupt"] != (key == "quick")
                        or data["id"] != case["id"] or data["kind"] != case["kind"]):
                    raise ValueError(f"Unexpected case or configuration: {path.name}")
                row = evaluate(data)
                if row["verdict"] == "uncertain":
                    raise ValueError(f'Unconfirmed overlap or incomplete observation: {key}{run} {case["id"]}')
                rows.append(dict(row, variant=key, run=run))
    if not rows:
        raise ValueError("No paired trials")
    return rows


def summarize(rows, cases):
    variants = []
    details = []
    for key, name in [("base", "기존 중단"), ("quick", "빠른 중단")]:
        group = [r for r in rows if r["variant"] == key]
        stops = [r for r in group if r["kind"] == "interrupt"]
        def ratio(kind):
            items = [r for r in group if r["kind"] == kind]
            return [sum(r["verdict"] == "pass" for r in items), len(items)]
        variants.append(dict(name=name, n=len(group), selected=False,
                             stopMs=median(r["stopMs"] for r in stops),
                             remoteMs=median(r["remoteMs"] for r in stops),
                             decisionMs=median(r["decisionMs"] for r in stops if r["decisionMs"] is not None),
                             interrupt=ratio("interrupt"), backchannel=ratio("backchannel")))
    before, after = variants
    chosen = (after["stopMs"] < before["stopMs"] and after["interrupt"][0] >= before["interrupt"][0]
              and after["backchannel"][0] >= before["backchannel"][0])
    variants[int(chosen)]["selected"] = True
    for case in cases:
        cells = []
        for key in ("base", "quick"):
            group = [r for r in rows if r["variant"] == key and r["id"] == case["id"]]
            count = sum(r["verdict"] == "pass" for r in group)
            cell = f"{count}/{len(group)} 통과"
            if case["kind"] == "interrupt":
                cell += "\n재생 " + " · ".join(str(r["stopMs"]) for r in group) + " ms"
                cell += "\n수신 " + " · ".join(str(r["remoteMs"]) for r in group) + " ms"
            else:
                cell += "\n" + " · ".join("유지" if r["verdict"] == "pass" else "중단 또는 추가 응답" for r in group)
            cells.append(cell)
        details.append(dict(name=case["label"], kind=case["kind"], values=cells))
    return dict(title="02 끼어들기 속도 재시험", intro="", variants=variants, cases=details, notes=[])


def export(folder, output, notes):
    reports = [("openai-turns", openai_html), ("comparison", comparison_html)]
    cases = json.loads((output / "openai-turns.json").read_text())["cases"]
    cases = [c for c in cases if c["kind"] in ("interrupt", "backchannel")]
    rows = load_pairs(folder, cases)
    section = summarize(rows, cases)
    section.update(intro=notes["intro"], notes=notes["notes"])
    for name, render in reports:
        path = output / (name + ".json")
        data = json.loads(path.read_text())
        data["interruptRetest"] = section
        html = render(data)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        path.with_suffix(".html").write_text(html)
    with (output / "interrupt-retest.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(["설정", "회차", "사례 ID", "유형", "판정", "재생 중단(ms)", "수신 종료(ms)",
                         "중단 결정(ms)", "버퍼 삭제 확인(ms)", "발화 종료 후 다음 응답(ms)",
                         "AI 시작 후 발화 시점(ms)", "취소 확인", "사용자 전사 수"])
        for r in rows:
            writer.writerow(["빠른 중단" if r["variant"] == "quick" else "기존 중단", r["run"], r["id"],
                             "끼어들기" if r["kind"] == "interrupt" else "맞장구", "통과" if r["verdict"] == "pass" else "실패",
                             r["stopMs"], r["remoteMs"], r["decisionMs"], r["clearMs"], r["nextAudioMs"],
                             r["offsetMs"], int(r["cancelled"]), r["userMessages"]])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    export(args.folder, args.output, {"intro": "맞장구 구분 · 자동에서 빠른 중단을 켜고 끈 결과입니다.",
                                      "notes": ["각 회차에서 같은 발화를 두 설정에 재생했습니다."]})
