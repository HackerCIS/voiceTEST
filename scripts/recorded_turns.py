"""Attach recording observations to the replay report without scoring API behavior.

python scripts/recorded_turns.py output/voice-benchmark /private/timings
The second directory holds A.json, B.json, C.json from call_timing.py.
Only call labels, timing measurements and their interpretation are exported.
"""
import argparse
import csv
import json
from pathlib import Path
from statistics import median

NAME = "AA 실서버"


def observe(case, calls):
    """Match the original interval exactly. A replay can create a new overlap or gap."""
    row = {"id": case["id"], "kind": case["kind"], "observed": None}
    ref = case["original"]
    if ref is None:
        return dict(row, label="원본 없음", note="무음을 늘려 만든 실험입니다. 원래 통화에는 이 길이의 쉼이 없습니다.")
    call, start = calls[ref["call"]], ref["startMs"]
    spans = [(a + start, b + start) for a, b in case["speech"]]
    human = {tuple(s) for s in call["human"]}
    if not all(s in human for s in spans):
        raise ValueError(f'Original audio boundaries changed for {case["id"]}')
    end = spans[-1][1]
    if case["kind"] in ("normal", "pause"):
        ai = next(((a, b) for a, b in call["ai"] if b > start), None)
        if ai is None:
            return dict(row, label="판정 보류", note="녹음에 이후 AI 음성이 없습니다.")
        a, b = ai
        gap = a - end
        row.update(activity=[[a - start, b - start]], latencyMs=gap)
        if case["kind"] == "pause":
            return dict(row, observed=gap >= 0, label="뒷말 대기" if gap >= 0 else "먼저 발화",
                        note=f"뒷말이 끝난 뒤 {gap / 1000:.2f}초 후 AI 음성이 들렸습니다. 두 부분을 한 턴으로 인식했는지는 알 수 없습니다."
                        if gap >= 0 else f"뒷말이 끝나기 {-gap / 1000:.2f}초 전 AI 음성이 시작됐습니다.")
        if any(end <= h < a for h, _ in call["human"]) or a < start:
            return dict(row, observed=None, label="판정 보류", latencyMs=None,
                        note="다른 발화가 있어 이 구간만의 응답 시간을 구분하기 어렵습니다.")
        return dict(row, observed=0 <= gap <= 10000, label="응답 관찰" if 0 <= gap <= 10000 else "범위 밖",
                    note=f"원래 통화에서 이 발화가 끝난 뒤 {gap / 1000:.2f}초 후 AI 음성이 시작됐습니다."
                    if gap >= 0 else "어르신 말이 끝나기 전에 AI 음성이 시작됐습니다.")

    active = next(((a, b) for a, b in call["ai"] if a < start < b), None)
    if active is None:
        previous = max((b for _, b in call["ai"] if b <= start), default=None)
        detail = f"AI 음성이 {(start - previous) / 1000:.2f}초 전에 끝났습니다." if previous is not None else "AI가 말하고 있지 않았습니다."
        return dict(row, label="겹침 없음", note=f"원본에서는 {detail} 브라우저 재생 때만 말을 겹쳤습니다.")
    a, b = active
    row["activity"] = [[a - start, b - start]]
    if case["kind"] == "backchannel":
        tail = b - end
        when = f"끝난 {tail} ms 뒤" if tail >= 0 else f"끝나기 {-tail} ms 전"
        return dict(row, observed=tail >= 600, tailMs=tail,
                    label="0.6초 이상" if tail >= 600 else "0.6초 미만",
                    note=f"맞장구가 {when}에 기존 AI 음성이 끝났습니다. 발화의 자연스러운 끝일 수도 있습니다.")
    stop = b - start
    return dict(row, observed=stop <= 1000, audioEndMs=stop, label="1초 내 종료" if stop <= 1000 else "1초 초과",
                note=f"어르신이 말하기 시작하고 {stop} ms 뒤 AI 음성이 끝났습니다. 요청 수용이나 응답 취소는 확인할 수 없습니다.")


def events(calls):
    """List the full, separate acoustic sample. These are not additional replay trials."""
    for name, call in calls.items():
        for r in call["responses"]:
            if r["status"] == "clean":
                yield (name, "일반 응답", *r["human"], "응답 지연", r["gap_ms"], None)
        for r in call["resumptions"]:
            yield (name, "이어 말하기 후보", r["before"][0], r["after"][1], "쉼 길이", r["pause_ms"],
                   r["ai_start_ms"] is None)
        for o in call["overlaps"]:
            if o["kind"] == "brief_human":
                yield (name, "짧은 겹침", *o["human"], "어르신 종료부터 AI 종료까지", o["ai_tail_ms"], o["ai_tail_ms"] >= 600)
            elif o["kind"] == "sustained_human":
                gap = o["ai_end_from_human_start_ms"]
                yield (name, "긴 겹침", *o["human"], "어르신 시작부터 AI 종료까지", gap, gap <= 1000)


def summarize(records):
    def group(kind):
        return [r for r in records if r[1] == kind]

    def ratio(rows):
        return [sum(r[-1] for r in rows), len(rows)]

    pauses = group("이어 말하기 후보")
    stops = group("긴 겹침")
    gaps = [r[-2] for r in group("일반 응답")]
    return {
        "normalN": len(gaps), "medianMs": median(gaps) if gaps else None,
        "pause": ratio(pauses), "shortPause": ratio([r for r in pauses if r[-2] < 2000]),
        "longPause": ratio([r for r in pauses if r[-2] >= 2000]),
        "brief": ratio(group("짧은 겹침")), "sustained": ratio(stops),
        "audioEndMs": median(r[-2] for r in stops) if stops else None,
    }


def update(folder, sources):
    report = folder / "comparison.json"
    data = json.loads(report.read_text(encoding="utf-8"))
    cases = data["cases"]
    names = sorted({c["original"]["call"] for c in cases if c["original"]})
    calls = {k: json.loads((sources / f"{k}.json").read_text()) for k in names}
    rows = [observe(c, calls) for c in cases]
    records = list(events(calls))
    stats = summarize(records)
    if (stats["normalN"], stats["medianMs"]) != (data["original"][-1]["n"], data["original"][-1]["medianMs"]):
        raise ValueError("Recording statistics do not match the original report")
    data["recorded"] = {
        "name": NAME, "description": "Adaptive와 Turn Detector를 적용한 서비스 통화입니다. 설정 정보는 사용자가 제공했고 시간은 원본의 두 음성 채널에서 측정했습니다.",
        "rows": rows, "summary": stats,
    }
    table = folder / "measurements.csv"
    with table.open(encoding="utf-8-sig", newline="") as f:
        header, *old = csv.reader(f)
    extra = ["AA 맞장구 종료부터 AI 종료까지(ms)", "AA 끼어들기 시작부터 AI 종료까지(ms)"]
    if header[-2:] != extra:
        header.extend(extra)
    with table.open("w", encoding="utf-8-sig", newline="") as f:
        out = csv.writer(f)
        out.writerow(header)
        for r in old:
            if r[1] != NAME:
                out.writerow(r + [""] * (len(header) - len(r)))
        labels = {"normal": "발화 종료", "pause": "이어 말하기", "backchannel": "추임새", "interrupt": "끼어들기"}
        for c, r in zip(cases, rows):
            out.writerow(["원본 관찰", NAME, c["id"], labels[c["kind"]], c["label"], c["source"],
                          r["label"], r.get("latencyMs"), None, None, None, None, None, None, r["note"],
                          r.get("tailMs"), r.get("audioEndMs")])
    with (folder / "aa-observations.csv").open("w", encoding="utf-8-sig", newline="") as f:
        out = csv.writer(f)
        out.writerow(["통화", "유형", "어르신 구간 시작(ms)", "어르신 구간 끝(ms)", "측정 항목", "측정값(ms)",
                      "관찰 조건 충족(뒷말 종료 전 AI 발화 시작 없음 / 짧은 겹침 뒤 600ms 이상 진행 / 긴 겹침 시작 후 1초 내 종료)"])
        for *values, match in records:
            out.writerow([*values, "" if match is None else int(match)])
    report.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report_folder", type=Path)
    parser.add_argument("timing_folder", type=Path)
    args = parser.parse_args()
    update(args.report_folder, args.timing_folder)
