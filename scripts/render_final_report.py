"""Build the offline Korean review. Run python scripts/render_final_report.py.

Only read the de-identified benchmark exports. No calls, audio files, server
connection, credentials or client-side requests are needed to rebuild the page.
"""
from __future__ import annotations

import base64
import csv
import json
import math
import re
from collections import Counter
from decimal import Decimal, ROUND_HALF_UP
from html import escape
from pathlib import Path
from statistics import mean, median

HERE = Path(__file__).resolve().parent
REPORTS = HERE.parent / "output" / "voice-benchmark"
KINDS = ("normal", "pause", "backchannel", "interrupt")
LABELS = ("일반 응답", "이어 말하기", "맞장구", "끼어들기")
STAGES = ("발화 끝→최종 종료 감지(ms)", "최종 종료 감지→응답 요청(ms)", "응답 요청→첫 출력(ms)")


def check(value, message):
    if not value:
        raise ValueError(message)


def seconds(ms, digits=2):
    return str((Decimal(str(ms)) / 1000).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP))


def fraction(pair):
    return f'{pair[0]}<span class="den"> / {pair[1]}</span>'


def load(folder):
    def js(name):
        return json.loads((folder / f"{name}.json").read_text(encoding="utf-8"))

    def csv_rows(name):
        with (folder / f"{name}.csv").open(encoding="utf-8-sig", newline="") as source:
            return list(csv.DictReader(source))

    browser, tuning, phone = map(js, ("comparison", "openai-turns", "phone-check"))
    rows, aa, cuts = map(csv_rows, ("speed-retest", "aa-observations", "interrupt-retest"))
    for key in ("cases", "speedRetest", "interruptRetest"):
        check(browser[key] == tuning[key], f"Conflicting sources for {key}")
    check(len(browser["rows"]) == 60 and len(tuning["rows"]) == 90 and len(cuts) == 42,
          "Verify historical test counts")
    variants = browser["speedRetest"]["variants"]
    check(len(variants) == 2 and variants[1]["selected"], "Verify selected profile")
    cases = {c["id"]: c for c in browser["cases"]}
    expected = Counter((v["name"], key, str(i + 1)) for v in variants for key, c in cases.items()
                       for i in range(3 if c["kind"] == "normal" else 2))
    check(Counter((r["설정"], r["사례 ID"], r["회차"]) for r in rows) == expected, "Unpaired trial or duplicate")
    rows.sort(key=lambda r: int(r["회차"]))
    stats = []
    for v in variants:
        group = [r for r in rows if r["설정"] == v["name"]]
        for r in group:
            check(LABELS[KINDS.index(cases[r["사례 ID"]]["kind"])] == r["유형"], "Case type mismatch")
            if r["유형"] in LABELS[:2]:
                check(sum(int(r[k]) for k in STAGES) == int(r["응답(ms)"]), "Stage sum mismatch")
        normal = [r for r in group if r["유형"] == LABELS[0]]
        times = sorted(int(r["응답(ms)"]) for r in normal)
        stops = [int(r["재생 중단(ms)"]) for r in group if r["유형"] == LABELS[-1]]
        check(len(group) == v["n"] and median(times) == v["medianMs"] and median(stops) == v["stopMs"]
              and v["under2"] == [sum(t <= 2000 for t in times), len(times)]
              and times[math.ceil(.9 * len(times)) - 1] == v["p90Ms"], "Speed summary differs from CSV")
        for key, label in zip(("pause", "backchannel", "interrupt"), LABELS[1:]):
            subset = [r for r in group if r["유형"] == label]
            check([sum(r["판정"] == "통과" for r in subset), len(subset)] == v[key], f"Bad {label} summary")
        stats.append({**v, "mean": mean(times), "stages": [mean(int(r[k]) for r in normal) for k in STAGES],
                      "normal": normal, "rows": group})
    # Findings in the narrative are specific to this study. Fail closed if new
    # measurements change a finding, instead of pairing new data with old prose.
    check([r["사례 ID"] for r in stats[1]["normal"] if int(r["응답(ms)"]) > 2000] == ["N3", "N3"],
          "Review slow cases")
    check(all(r["판정"] == "통과" for r in rows) and
          all(r["합쳐진 추가 전사 수"] == "1" and r["생성 수"] == "1"
              for r in stats[1]["rows"] if r["유형"] == LABELS[1]), "Review turn handling")
    summary = browser["recorded"]["summary"]
    general = [int(r["측정값(ms)"]) for r in aa if r["유형"] == "일반 응답"]
    check(len(general) == summary["normalN"] and median(general) == summary["medianMs"], "AA response mismatch")
    pauses = [r for r in aa if r["유형"] == "이어 말하기 후보"]
    check(sum(r["통화"] == "C" for r in pauses) == 95, "Review AA concentration")
    for name, group in (("pause", pauses), ("shortPause", [r for r in pauses if int(r["측정값(ms)"]) < 2000]),
                        ("longPause", [r for r in pauses if int(r["측정값(ms)"]) >= 2000]),
                        ("brief", [r for r in aa if r["유형"] == "짧은 겹침"]),
                        ("sustained", [r for r in aa if r["유형"] == "긴 겹침"])):
        check([sum(list(r.values())[-1] == "1" for r in group), len(group)] == summary[name], "AA "+name)
    check(phone["snapshot"]["profile"] == "adaptive_server" and not phone["linkedByCallId"]
          and phone["provider"]["status"] == "completed" and phone["provider"]["direction"] == "inbound",
          "Review phone data context")
    return browser, tuning, phone, stats


def score(rows, key):
    sample = [r for r in rows if r["kind"] == key]
    return [sum(r["verdict"] == "pass" for r in sample), len(sample)]


def row_html(title, note, ms, results, stop, featured=False):
    cells = []
    for name, pair in zip(("이어 말하기", "맞장구 무시", "끼어들기"), results):
        tone = "all" if pair[0] == pair[1] else "some" if pair[0] else "zero"
        cells.append(f'<td data-label="{name}"><span class="ratio {tone}">{fraction(pair)}</span></td>')
    stop_value = f"{seconds(stop, 3)}초" if stop is not None else "측정 불가"
    return f'''<tr class="{'feature' if featured else 'ordinary'}">
      <th scope="row"><b>{escape(title)}</b><small>{escape(note)}</small></th>
      <td data-label="일반 응답"><div class="speed"><span class="track"><i style="width:{ms/40:.2f}%"></i></span>
      <b>{seconds(ms)}초</b></div></td>{''.join(cells)}
      <td data-label="중단 시간">{stop_value}</td></tr>'''


def comparison(data, stats):
    current = stats[1]
    result = [row_html("02  OpenAI 최적화", "후속 시험 · 34회", current["medianMs"],
                       [current[k] for k in KINDS[1:]], current["stopMs"], True)]
    notes = ("ElevenLabs 에이전트", "최초 자동 설정", "ElevenLabs + OpenAI", "Sohri Realtime")
    for m, note in zip(data["models"], notes, strict=True):
        rows = [r for r in data["rows"] if r["mode"] == m["id"]]
        check(len({r["id"] for r in rows}) == 15, "Missing comparison case")
        ms = median(r["latencyMs"] for r in rows if r["kind"] == "normal")
        stops = [r["stopMs"] for r in rows if r["kind"] == "interrupt" and r["verdict"] == "pass"]
        result.append(row_html(m["name"], note, ms, [score(rows, k) for k in KINDS[1:]],
                               median(stops) if stops else None))
    return "".join(result)


def profile_rows(data):
    lines = []
    for p in data["profiles"]:
        rows = [r for r in data["rows"] if r["mode"] == p["id"]]
        latency = seconds(median(r["latencyMs"] for r in rows if r["kind"] == "normal"))
        cells = "".join(f'<td data-label="{label}">{fraction(score(rows, k))}</td>'
                        for k, label in zip(KINDS[1:], LABELS[1:]))
        lines.append(f'<tr><th scope="row">{escape(p["name"])}</th><td data-label="일반 응답">{latency}초</td>{cells}</tr>')
    return "".join(lines)


def breakdown(stats):
    total = max(s["mean"] for s in stats)
    lines = []
    for idx, s in enumerate(stats):
        segments = "".join(f'<span class="part p{i}" style="width:{x/total*100:.4f}%">{seconds(x)}</span>'
                           for i, x in enumerate(s["stages"]))
        lines.append(f'<div class="breakrow"><b>{("변경 전","변경 후")[idx]}</b><div class="parts">{segments}</div>'
                     f'<strong>{seconds(s["mean"])}초</strong></div>')
    return "".join(lines)


def case_means(data, stats):
    lines = []
    for c in data["cases"]:
        if c["kind"] != "normal":
            continue
        previous, latest = [mean(int(r["응답(ms)"]) for r in v["normal"]
                                 if r["사례 ID"] == c["id"]) for v in stats]
        check(0 < latest <= previous < 4000, "Review case chart axis and findings")
        low = ' slow' if latest > 2000 else ''
        lines.append(f'''<div class="barcase{low}">
          <div>{escape(c["label"])}</div>
          <div class="race" aria-hidden="true">
            <i style="width:{previous/40:.3f}%"></i><i style="width:{latest/40:.3f}%"></i>
          </div>
          <div class="means"><span>{seconds(previous)}초</span> → <b>{seconds(latest)}초</b></div>
        </div>''')
    return "".join(lines)


def samples(data, stats):
    titles = ("응답까지 걸린 시간", "뒷말 종료 후 응답 시간", "맞장구 뒤 반응", "기존 답변이 멈출 때까지")
    criteria = (
        "어르신의 말이 끝난 뒤 AI가 처음 들릴 때까지 쟀습니다. 2초를 넘긴 값에는 별표를 붙였습니다.",
        "두 부분을 다 듣고 한 번만 답했는지 봤습니다. 1.65초와 2.30초 사례는 같은 주차 이야기의 쉼만 늘렸습니다.",
        "추임새 뒤에도 기존 답변이 0.6초 이상 이어지고 추가 답변을 만들지 않아야 통과합니다.",
        "어르신이 말을 시작한 뒤 1초 안에 기존 음성이 멈추고, 새 발화를 인식해 다시 답해야 통과합니다.",
    )
    panels = []
    for k, kind in enumerate(KINDS):
        lines = []
        for c in data["cases"]:
            if c["kind"] != kind:
                continue
            cols = []
            for label, s in zip(("변경 전", "변경 후"), stats):
                readings = []
                for r in s["rows"]:
                    if c["id"] != r["사례 ID"]:
                        continue
                    if k == 2:
                        readings.append("계속 말함" if r["판정"] == "통과" else "중단")
                    else:
                        x = int(r["재생 중단(ms)" if k == 3 else "응답(ms)"])
                        value = seconds(x, 3) + '초'
                        readings.append(f'<em>{value}*</em>' if k == 0 and x > 2000 else value)
                cols.append(f'<td data-label="{label}">'+'<i> · </i>'.join(readings)+'</td>')
            lines.append(f'<tr><th scope="row">{escape(c["label"])}</th>{"".join(cols)}</tr>')
        panels.append(f'''<section class="samples" id="group-{k}" aria-labelledby="case-{k}">
          <h4 id="case-{k}">{titles[k]}</h4><p>{criteria[k]}</p>
          <table class="compact"><thead><tr><th>사례</th><th>변경 전</th><th>변경 후</th></tr></thead>
          <tbody>{''.join(lines)}</tbody></table></section>''')
    return "".join(panels)


def render(folder=REPORTS):
    data, old, phone, stats = load(folder)
    before, after = stats
    snapshot, completed, probe = (phone[k] for k in ("snapshot", "provider", "preflight"))
    aa = data["recorded"]["summary"]
    matches = [r["latencyMs"] for r in data["recorded"]["rows"] if r["kind"] == "normal"]
    cut0, cut1 = data["interruptRetest"]["variants"]
    slow = [seconds(int(r["응답(ms)"])) for r in after["normal"] if r["사례 ID"] == "N3"]
    def dots(v):
        yes, total = v["under2"]
        return "".join('<i></i>' if n < yes else '<i class="over"></i>' for n in range(total))
    params = {
        "matrix": comparison(data, stats), "stages": breakdown(stats),
        "means": case_means(data, stats), "caseTables": samples(data, stats), "profiles": profile_rows(old),
        "improvement": f'{100*(1-after["medianMs"]/before["medianMs"]):.1f}',
        "saving": seconds(before["medianMs"] - after["medianMs"]),
        "cutBefore": seconds(cut0["stopMs"], 3), "cutAfter": seconds(cut1["stopMs"], 3),
        "slow": " · ".join(x + "초" for x in slow),
        "duration": completed["durationSec"],
        "response04": seconds(snapshot["lastResponseMs"], 3),
        "stop04": seconds(snapshot["lastStopMs"], 3), "acks": snapshot["ignored"],
        "interrupts": snapshot["interrupted"],
        "simNormal": " · ".join(seconds(x, 3) + "초" for x in probe["normalMs"].values()),
        "simStop": seconds(probe["interruption"]["clearRequestMs"], 3),
        "simPause": seconds(probe["pause"]["responseMs"], 3),
        "aaMedian": seconds(aa["medianMs"]), "aaCount": aa["normalN"],
        "aaMatched": seconds(median(matches)), "aaStop": seconds(aa["audioEndMs"]),
        "shortPause": fraction(aa["shortPause"]), "longPause": fraction(aa["longPause"]),
        "aaPause": fraction(aa["pause"]), "aaBrief": fraction(aa["brief"]),
        "aaLong": fraction(aa["sustained"]),
        "csv": base64.b64encode((folder / "speed-retest.csv").read_bytes()).decode("ascii"),
    }
    for key, v in zip(("before", "after"), stats):
        params.update({key: seconds(v["medianMs"]), key+"Mean": seconds(v["mean"]),
                       key+"P90": seconds(v["p90Ms"]), key+"Stop": seconds(v["stopMs"], 3),
                       key+"Count": v["under2"][0], key+"Dots": dots(v),
                       key+"Detect": seconds(v["stages"][0]),
                       key+"Pause": seconds(median(int(r["응답(ms)"]) for r in v["rows"] if r["유형"] == LABELS[1]))})
    for k in KINDS[1:]:
        params[k] = fraction(after[k])
    template = (HERE / "final_report.html.in").read_text(encoding="utf-8")
    return re.sub(r"@@(\w+)@@", lambda m: str(params[m[1]]), template)


if __name__ == "__main__":
    target = REPORTS / "final-report.html"
    target.write_text(render(), encoding="utf-8")
    print(target)
