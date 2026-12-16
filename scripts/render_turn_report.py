"""Render a local, self-contained Korean HTML report from reviewed turn results.

Usage: python scripts/render_turn_report.py input.json output.html
Only pass anonymized labels and notes. This renderer never opens audio files.
"""
from __future__ import annotations

import argparse
import json
from html import escape
from pathlib import Path
from statistics import median

KINDS = {
    "normal": "발화 종료",
    "pause": "이어 말하기",
    "backchannel": "추임새 무시",
    "interrupt": "끼어들기 수용",
}
VERDICTS = {"pass": "통과", "fail": "실패", "uncertain": "판정 보류", "missing": "미측정"}
EVALUABLE = {"pass", "fail"}


def text(value) -> str:
    return escape(str(value)) if value is not None else ""


def ms(value) -> str:
    if value is None:
        return "—"
    decimals = 0 if int(value) == value else 1
    return f"{value:,.{decimals}f}<small> ms</small>"


def verdict(row: dict) -> str:
    status = row["verdict"]
    return f'<span class="tag {status}">{VERDICTS[status]}</span>'


def points(rows: list[dict]) -> str:
    n = sum(row["verdict"] in EVALUABLE for row in rows)
    passed = sum(row["verdict"] == "pass" for row in rows)
    return fraction(passed, n)


def fraction(passed: int, n: int) -> str:
    if not n:
        return '<span class="muted" aria-label="판정 가능 사례 없음">—</span>'
    return (
        f'<b aria-label="{n}건 중 {passed}건 통과">{passed}<span> / {n}</span></b>'
        f'<meter aria-hidden="true" min="0" max="{n}" value="{passed}"></meter>'
    )


def recording_score(recorded) -> str:
    rows = [r for r in recorded["rows"] if r["observed"] is not None]
    labels = ("10초 내 응답", "뒷말까지 대기", "0.6초 이상 지속", "1초 내 종료")
    cells = []
    for (kind, title), label in zip(KINDS.items(), labels):
        group = [r for r in rows if r["kind"] == kind]
        count = sum(r["observed"] for r in group)
        value = f'{count}<span> / {len(group)}</span>' if group else "—"
        cells.append(f'<td data-label="{title}"><b>{value}</b><small>{label}</small></td>')
    times = [r["latencyMs"] for r in rows if r["kind"] == "normal"]
    stops = [r["audioEndMs"] for r in rows if r["kind"] == "interrupt"]
    return f"""<tr class="recording">
      <th scope="row">{text(recorded['name'])}<small>통화 녹음 관찰</small></th>
      <td class="latency" data-label="응답 중앙값"><b>{ms(median(times)) if times else "—"}</b><small>n = {len(times)}</small></td>
      {''.join(cells)}
      <td class="latency" data-label="AI 음성 종료"><b>{ms(median(stops)) if stops else "—"}</b><small>음성 종료 · n = {len(stops)}</small></td>
    </tr>"""


def recording_overview(stats):
    def ratio(key):
        n, total = stats[key]
        return f"{n} / {total}" if total else "—"

    return f"""
    <p>아래는 원본 전체에서 찾은 구간입니다. 위 표와 일부 같은 구간이 포함돼 있어 두 표의 건수를 합산하지 않습니다.</p>
    <div class="observations">
      <div><h3>일반 응답</h3><b>{ms(stats["medianMs"])}</b><p>겹치지 않은 응답 {stats["normalN"]}건의 중앙값</p></div>
      <div><h3>이어 말하기 후보</h3><b>{ratio("pause")}</b><p>어르신이 다시 말을 마칠 때까지 AI가 발화를 시작하지 않은 경우</p></div>
      <div><h3>짧게 겹친 발화</h3><b>{ratio("brief")}</b><p>0.6초 이하 발화가 끝난 뒤에도 AI 음성이 0.6초 이상 이어진 경우</p></div>
      <div><h3>길게 겹친 발화</h3><b>{ratio("sustained")}</b><p>1초 이상 발화가 시작되고 1초 안에 AI 음성이 끝난 경우 · 중앙값 {ms(stats["audioEndMs"])}</p></div>
    </div>
    <p class="pause-note"><b>쉼 길이별 대기</b> &ensp; 0.35초 이상 2초 미만은 <b>{ratio("shortPause")}</b>건,
      2초 이상 2.5초 이하는 <b>{ratio("longPause")}</b>건에서 뒷말까지 기다렸습니다.
      2초는 분석 구간을 나눈 기준입니다. 서버에 설정된 대기 시간은 녹음으로 확인할 수 없습니다.</p>
    <p class="foot">짧은 겹침과 긴 겹침은 AI가 먼저 0.25초 이상 말한 뒤 두 목소리가 0.25초 이상 함께 들린 구간입니다.
    길이는 어르신 발화 전체를 기준으로 나눴습니다. 짧은 발화가 모두 맞장구이거나 긴 발화가 모두 끼어들기인지는 판단하지 않았습니다.</p>"""


def scores(models, groups, index, recorded=None) -> str:
    report = []
    for model in models:
        grouped = [[index[model["id"], case["id"]] for case in cases] for cases in groups.values()]
        times = [r["latencyMs"] for r in grouped[0]
                 if r["verdict"] in EVALUABLE and r.get("latencyMs") is not None]
        latency = ms(median(times)) if times else "—"
        stops = [r["stopMs"] for r in grouped[-1] if r["verdict"] == "pass" and r.get("stopMs") is not None]
        stop_time = ms(median(stops)) if stops else "—"
        report.append(
            f'<tr><th scope="row">{text(model["name"])}</th>'
            f'<td class="latency" data-label="응답 중앙값"><b>{latency}</b><small>n = {len(times)}</small></td>'
            + "".join(f'<td data-label="{label}">{points(rows)}</td>'
                      for label, rows in zip(KINDS.values(), grouped))
            + f'<td class="latency" data-label="중단 중앙값"><b>{stop_time}</b></td></tr>'
        )
    if recorded:
        report.append(recording_score(recorded))
    title = "".join(f'<th scope="col">{label}</th>' for label in KINDS.values())
    return f"""
    <div class="pane scroll" tabindex="0" role="region" aria-label="모델별 결과표">
      <table class="scores">
        <thead><tr><th scope="col">모델</th><th scope="col">응답 중앙값</th>{title}<th scope="col">중단 중앙값</th></tr></thead>
        <tbody>{''.join(report)}</tbody>
      </table>
    </div>"""


def timeline(case: dict, models, index) -> str:
    """Render de-identified time ranges, never embedded speech."""
    if not case.get("speech"):
        return ""
    start = -1000 if case["kind"] in ("interrupt", "backchannel") else 0
    end = 20000 if case["kind"] == "backchannel" else 14000 if case["speech"][-1][1] > 4500 else 10000

    def position(t):
        return 100 * (t - start) / (end - start)

    def track(name, spans, css):
        bars = "".join(
            f'<i style="left:{position(max(a, start)):.3f}%;width:{position(min(b, end)) - position(max(a, start)):.3f}%"></i>'
            for a, b in spans if a < end and b > start
        )
        return f'<div><b>{text(name)}</b><div class="lane {css}">{bars}</div></div>'

    ticks = "".join(f'<span style="left:{position(t):.3f}%">{t // 1000}초</span>' for t in range(0, end, 4000 if end > 14000 else 2000))
    tracks = track("어르신", case["speech"], "caller")
    legend = ""
    for model in models:
        row = index[model["id"], case["id"]]
        if model.get("recording"):
            if row.get("observed") is None:
                continue
            legend = " 보라색은 원본에서 해당 발화와 짝을 이룬 AI 음성 구간입니다."
        tracks += track(model["name"], row.get("activity", []), "recorded" if model.get("recording") else "reply")
    return f"""<figure><figcaption>어르신이 말하기 시작한 순간이 0초입니다. 초록은 입력 발화, 파랑은 브라우저의 AI 음성입니다.{legend} {end // 1000}초까지 표시합니다.</figcaption>
    <div class="plot"><div><b></b><div class="scale">{ticks}</div></div>{tracks}</div></figure>"""


def case_panel(case: dict, number: int, models, index) -> str:
    kind = case["kind"]
    results = []
    notes = []
    for model in models:
        row = index[model["id"], case["id"]]
        name = text(model["name"])
        times = [f'{label} {ms(row[key])}' for key, label in
                 (("stopMs", "중단"), ("latencyMs", "응답")) if row.get(key) is not None]
        if (row.get("latencyMs") or 0) < 0:
            times = [f'{ms(abs(row["latencyMs"]))} 일찍 시작']
        if model.get("recording"):
            tag = "observed" if row["observed"] is not None else "missing"
            badge = f'<span class="tag {tag}">{text(row["label"])}</span>'
            if "audioEndMs" in row:
                times.append(f'종료 {ms(row["audioEndMs"])}')
            if "tailMs" in row:
                times.append(f'종료 {ms(abs(row["tailMs"]))} {"전" if row["tailMs"] < 0 else "후"}')
        else:
            badge = verdict(row)
        results.append(
            f'<div class="cell"><strong>{name}</strong>{badge}'
            f'<span class="measure">{"<br>".join(times)}</span></div>'
        )
        notes.append(
            f'<div><dt>{name}</dt><dd>{text(row.get("note")) or VERDICTS.get(row.get("verdict"), "")}</dd></div>'
        )
    return f"""
    <details class="trial pane" data-kind="{kind}">
      <summary>
        <div class="subject">
          <span class="kicker">{number:02} &ensp; {KINDS[kind]}</span>
          <h3>{text(case["label"])}</h3>
          <span class="source">{text(case["source"])}</span>
        </div>
        <div class="results">{''.join(results)}</div>
        <span class="expand" aria-hidden="true"></span>
      </summary>
      <div class="notes"><p>{text(case.get("detail"))}</p>{timeline(case, models, index)}<dl>{''.join(notes)}</dl></div>
    </details>"""


def bullet_list(items) -> str:
    return "<ul>" + "".join(f"<li>{text(item)}</li>" for item in items) + "</ul>"


def retest_section(data: dict, key: str, label: str, columns: dict, note: str, historical=False) -> str:
    """Use the supplied variant order in both tables, including repeat trials."""
    variants = data["variants"]
    labels = [text(v["name"]) for v in variants]
    headers = "".join(f'<th scope="col">{title}</th>' for title in columns.values())
    previous = "이전 " if historical else ""
    summary = []
    for variant, name in zip(variants, labels):
        selected = variant.get("selected")
        tag = ""
        if selected:
            tag = ' <span class="tag">이전 선택</span>' if historical else ' <span class="tag pass">재시험 선택</span>'
        css = ' class="selected"' if selected and not historical else ""
        cells = []
        for field, title in columns.items():
            if field.endswith("Ms"):
                cells.append(f'<td class="latency" data-label="{title}"><b>{ms(variant.get(field))}</b></td>')
            else:
                cells.append(f'<td data-label="{title}">{fraction(*variant[field])}</td>')
        summary.append(f'<tr{css}><th scope="row">{name}{tag}<small>총 {int(variant["n"])}회 측정</small></th>'
                       + "".join(cells) + "</tr>")
    details = []
    for case in data["cases"]:
        kind = {"backchannel": "맞장구", "interrupt": "끼어들기"}.get(case.get("kind"))
        badge = f"<small>{kind}</small>" if kind else ""
        values = "".join(
            f'<td data-label="{name}">{text(value)}</td>'
            for name, value in zip(labels, case["values"], strict=True)
        )
        details.append(f'<tr><th scope="row">{badge}{text(case["name"])}</th>{values}</tr>')
    header = "".join(f'<th scope="col">{name}</th>' for name in labels)
    return f"""
    <section id="{key}-retest" class="retest-section">
      <p class="kicker">{previous}재시험 · 설정 {len(variants)}종 · 총 {sum(int(v["n"]) for v in variants)}회 측정</p>
      <h2>{previous}{text(data.get("title") or label)}</h2>
      <p>{text(data["intro"])}</p>
      <div class="pane scroll" role="region" tabindex="0" aria-label="{label} 요약">
        <table class="scores"><thead><tr><th scope="col">설정</th>{headers}</tr></thead>
          <tbody>{''.join(summary)}</tbody></table>
      </div>
      <p class="foot">{note} 분수는 통과 횟수 / 판정 가능한 횟수입니다.</p>
      <div class="findings"><h3>{previous}재시험에서 확인한 점</h3>{bullet_list(data["notes"])}</div>
      <details class="config pane">
        <summary>{previous}재시험 사례별 결과 · {len(details)}건<span class="expand" aria-hidden="true"></span></summary>
        <div class="scroll" role="region" tabindex="0" aria-label="{label}의 사례별 측정값">
          <table><thead><tr><th scope="col">사례</th>{header}</tr></thead><tbody>{''.join(details)}</tbody></table>
        </div>
      </details>
      <p class="foot"><a href="{key}-retest.csv" download>{previous}{label} 측정값 내려받기 (CSV)</a></p>
    </section>"""


def speed_retest(data: dict | None) -> str:
    if not data:
        return ""
    return retest_section(data, "speed", "02 응답 속도 재시험", {
        "medianMs": "응답 중앙값", "p90Ms": "응답 90백분위", "under2": "2초 이내 응답",
        "pause": "이어 말하기", "backchannel": "맞장구 유지", "interrupt": "끼어들기 통과",
        "stopMs": "재생 중단 중앙값",
    }, "응답 시간은 일반 발화가 끝난 뒤 AI의 첫 음성까지 걸린 시간입니다. "
       "90백분위는 측정한 응답 중 약 90%가 이 시간 안에 시작됐다는 뜻입니다. "
       "재생 중단은 어르신이 끼어든 순간부터 브라우저에서 AI 음성이 멈출 때까지 걸린 시간입니다.")


def interrupt_retest(data: dict | None, *, historical=False) -> str:
    if not data:
        return ""
    return retest_section(data, "interrupt", "02 끼어들기 속도 재시험", {
        "decisionMs": "중단 결정 중앙값", "stopMs": "재생 중단 중앙값", "remoteMs": "수신 중단 중앙값",
        "backchannel": "맞장구 유지", "interrupt": "끼어들기 통과",
    }, "모든 시간은 어르신이 말을 시작한 순간부터 잽니다. 중단 결정은 브라우저가 끼어들기로 판단한 시점, "
       "재생 중단은 브라우저의 마지막 출력 음성, 수신 중단은 WebRTC로 들어오는 AI 음성이 멈춘 시점을 기준으로 합니다. "
       "AI가 중간에 쉬면 마지막 출력 음성이 중단 결정보다 앞설 수 있습니다.", historical)


def retests(data: dict) -> tuple[str, str]:
    speed = speed_retest(data.get("speedRetest"))
    interruption = interrupt_retest(data.get("interruptRetest"), historical=bool(speed))
    links = '<a href="#speed-retest">02 응답 속도 재시험</a>' if speed else ""
    if interruption:
        links += f'<a href="#interrupt-retest">{"이전 " if speed else ""}02 끼어들기 재시험</a>'
    return links, speed + interruption


def render(data: dict) -> str:
    models, cases = data["models"], data["cases"]
    groups = {kind: [case for case in cases if case["kind"] == kind] for kind in KINDS}
    index = {(m["id"], c["id"]): {"verdict": "missing"} for m in models for c in cases}
    if not models or not cases or len(index) != len(models) * len(cases):
        raise ValueError("Expected non-empty models and cases with unique IDs")
    seen = set()
    for row in data["rows"]:
        key = row["mode"], row["id"]
        if key in seen or key not in index or row["verdict"] not in VERDICTS:
            raise ValueError(f"Duplicate or invalid result: {key}")
        seen.add(key)
        index[key] = row
    counts = {v: sum(r["verdict"] == v for r in index.values()) for v in VERDICTS}
    retest_links, latest = retests(data)
    previous = "이전 " if latest else ""
    recorded = data.get("recorded")
    tuned = data.get("openaiRetest")
    retest = f"""<p class="retest"><b>{previous}02 턴 설정 재시험</b> &ensp;{text(tuned)}
      <a href="openai-turns.html">5개 설정별 결과 보기 →</a></p>""" if tuned else ""
    display = list(models)
    reference = ""
    if recorded:
        display.append({**recorded, "id": "aa", "recording": True})
        matched = {row["id"]: row for row in recorded["rows"]}
        if len(matched) != len(recorded["rows"]) or set(matched) != {c["id"] for c in cases}:
            raise ValueError("Expected exactly one recording reference per case")
        index.update({("aa", k): v for k, v in matched.items()})
        eligible = sum(row["observed"] is not None for row in matched.values())
        reference = f"""<p class="aa-note"><b>AA 실서버</b>는 같은 발화가 원래 통화에서 나온 시점에 맞춰 {len(cases)}건 중 {eligible}건을 관찰했습니다.
        분수는 각 칸의 음성 조건에 해당하는 건수입니다. 추임새를 의도적으로 무시했는지, 끼어들기를 인식했는지는 녹음만으로 확정할 수 없습니다.
        <a href="#original">전체 통화 결과 보기 ↓</a></p>"""
    title = text(data["title"])
    filters = "".join(
        f'<button type="button" data-filter="{k}" aria-pressed="false">{KINDS[k]} <span>{len(g)}</span></button>'
        for k, g in groups.items() if g
    )
    descriptions = "".join(
        f'<div><dt>{text(m["name"])}</dt><dd>{text(m["description"])}</dd></div>' for m in display
    )
    panels = "".join(case_panel(c, i, display, index) for i, c in enumerate(cases, 1))
    original = "".join(
        f'<tr><th scope="row">{text(r["source"])}</th><td data-label="측정 건수">{int(r["n"])}</td>'
        f'<td data-label="중앙값">{ms(r.get("medianMs"))}</td><td data-label="95백분위">{ms(r.get("p95Ms"))}</td>'
        f'<td>{text(r.get("description"))}</td></tr>' for r in data["original"]
    )
    return f"""<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'">
<title>{title}</title>
<style>:root{{--models:{len(display)}}}{STYLE}</style>
</head>
<body>
<header><div class="wrap">
  <div class="mast"><b><svg aria-hidden="true" width="44" height="25" viewBox="0 0 44 25">
  <path d="M2 11v3M8 8v9M14 2v21M20 6v13M26 10v5M32 4v17M38 8v9M44 11v3"
        fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round"/></svg>VOICE LAB</b>
  <span>{text(data["date"])}</span></div>
  <h1>{title}</h1><p>{text(data["intro"])}</p>
  <nav aria-label="보고서 목차">{retest_links}
    <a href="#scores">{previous}모델 비교</a><a href="#cases">{previous}사례별 판정</a>
    <a href="#original">{"AA 실서버" if recorded else "원본 통화"}</a><a href="#methods">측정 기준</a></nav>
</div></header>
<main class="wrap">
{latest}
  <section id="scores">
    <h2>{previous}모델별 결과</h2>
    <p>브라우저 시험은 <b>통과 건수 / 판정 가능한 건수</b>로 표시했습니다. 판정 보류 {counts["uncertain"]}건과 미측정 {counts["missing"]}건은 분모에서 제외했습니다.</p>
{scores(models, groups, index, recorded)}
    {reference}
    {retest}
    <p class="foot">응답은 일반 발화 종료부터 AI의 첫 음성까지 걸린 시간입니다. 브라우저 중단 시간은 끼어들기가 수용된 경우에만 측정했습니다. 1,000 ms는 1초입니다.</p>
    <div class="findings"><h3>주요 관찰</h3>{bullet_list(data["findings"])}</div>
    <details class="config pane"><summary>모델별 설정<span class="expand" aria-hidden="true"></span></summary>
    <dl>{descriptions}</dl></details>
  </section>
  <section id="cases">
    <h2>{previous}사례별 판정</h2><p class="hint">사례를 누르면 시험 조건과 모델별 판정 근거를 확인할 수 있습니다.</p>
    <div class="toolbar" hidden>
      <div role="group" aria-label="사례 유형 필터"><button type="button" data-filter="all" aria-pressed="true">전체 <span>{len(cases)}</span></button>{filters}</div>
      <button type="button" id="toggle">모두 펼치기</button>
      <span class="sr" role="status" id="counter"></span>
    </div>
{panels}
  </section>
  <section id="original">
    <h2>{"AA 실서버 · 전체 통화" if recorded else "원본 통화에서 측정한 시간"}</h2>
{recording_overview(recorded["summary"]) if recorded else ""}
    <div class="pane scroll" tabindex="0" role="region" aria-label="원본 통화별 시간표">
    <table class="original"><thead><tr><th scope="col">통화</th><th scope="col">측정 건수</th>
    <th scope="col">중앙값</th><th scope="col">95백분위</th><th scope="col">관찰 내용</th></tr></thead>
    <tbody>{original}</tbody></table></div>
  </section>
  <section id="methods"><h2>{previous}측정 기준과 한계</h2>
    <div class="columns"><div><h3>측정 방법</h3>{bullet_list(data["methods"])}</div>
      <div><h3>해석할 때 유의할 점</h3>{bullet_list(data["limitations"])}</div></div>
  </section>
</main>
<script>{SCRIPT}</script>
</body></html>"""


STYLE = """
*{box-sizing:border-box}
:root{--ink:#152638;--dim:#4e6173;--line:#d9e2e7;--accent:#006c61}
html{font:15px/1.65 -apple-system,BlinkMacSystemFont,"Apple SD Gothic Neo","Noto Sans KR","Malgun Gothic",sans-serif;color:var(--ink);background:#f6f8fa;word-break:keep-all;overflow-wrap:anywhere;font-variant-numeric:tabular-nums}
body,h1,h2,h3,p,ul,dl,dd{margin:0}
.wrap{max-width:1176px;padding:0 36px;margin:auto}
header{background:#11293e;color:#fff}
.mast,.mast b,nav,.toolbar,.toolbar div,summary{display:flex;align-items:center}
.mast{justify-content:space-between;padding-top:32px;color:#c7d9e6;font-size:14px}
.mast b{gap:13px;letter-spacing:.16em;color:#8fe5d2;font-size:13px}
h1,h2,h3{line-height:1.4;letter-spacing:-.035em}
h1{font-size:clamp(27px,4vw,42px);margin:34px 0 12px}
header p{color:#dce8f0;max-width:920px;font-size:16px}
nav{gap:8px 24px;flex-wrap:wrap;margin-top:32px;border-top:1px solid #385065;padding:14px 0}
a{color:#a7e7df;text-decoration:none;font-weight:600;font-size:14px}
a:hover{text-decoration:underline}
:focus-visible{outline:3px solid #3476e0;outline-offset:3px}
section{padding-top:40px}
h2{font-size:24px;margin-bottom:8px}
p,.source{color:var(--dim)}
p b,dt{color:var(--ink)}
.pane{border:1px solid var(--line);border-radius:13px;background:#fff}
.scroll{overflow:auto;margin-top:17px}
table{min-width:770px;width:100%;border-collapse:collapse;text-align:center}
td,th{padding:15px 12px}
thead{background:#ebf0f4;color:#46586a;font-size:13px}
th:first-child{text-align:left;padding-left:20px}
tbody tr{border-top:1px solid #e5ebf0}
.scores b{font-size:18px}
.scores b span,small{color:var(--dim);font-size:13px;font-weight:500}
.latency>small{display:block}
.latency b{color:#244f95}
.selected{background:#eaf7f4}
.selected th{color:var(--accent)}
.selected .tag{border:1px solid #92c8ba}
.retest-section th small{display:block}
.retest-section .tag,.retest-section .latency b{white-space:nowrap}
#speed-retest .scores th,#speed-retest .scores td{padding-inline:8px}
#speed-retest .scores th:first-child{padding-left:18px}
#speed-retest .scores th[scope="row"]{width:20%}
.retest-section .selected{background:#eaf7f4;color:var(--accent)}
.retest-section .kicker{margin-bottom:4px}
.retest-section details .scroll{margin:0;border-radius:0 0 12px 12px}
.retest-section details td{white-space:pre-wrap;font-size:14px}
.retest-section a{color:#244f95;text-decoration:underline}
.recording{background:#f2f0fc;border-top:2px solid #ddd8ef}
.recording small:not(b small){display:block;font-size:12px;line-height:1.5;margin-top:3px;color:#5c5575}
.recording th,.recording b,.aa-note b,.aa-note a,.observations b{color:#524187}
.aa-note{margin-top:12px;font-size:14px}
.retest{background:#eaf0fb;color:#274165;font-size:14px;margin-top:13px;padding:14px 18px;border-radius:9px}
.retest a{color:#244f95;text-decoration:underline}
.aa-note a{white-space:nowrap;text-decoration:underline}
.tag.observed{background:#eeebf9;color:#58468c}
.observations{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin:16px 0}
.observations>div{background:white;padding:16px;border:1px solid #dedbee;border-radius:12px}
.observations h3{font-size:15px}
.observations b{display:block;font-size:23px;margin:6px 0}
.observations p{font-size:13px}
.pause-note{background:#f0eef8;padding:14px 18px;border-radius:10px}
meter{width:70px;height:6px;display:block;margin:6px auto 0;border:none;background:#e5ebec;border-radius:4px}
meter::-webkit-meter-bar{border:none;background:#e5ebec}
meter::-webkit-meter-optimum-value{background:#138775;border-radius:4px}
meter::-moz-meter-bar{background:#138775}
.foot{font-size:13px;margin-top:9px}
.findings{padding:18px 22px;background:#e4f3ef;border-left:4px solid #108474;border-radius:0 10px 10px 0;margin:22px 0 14px}
.findings h3,li::marker,.kicker{color:var(--accent)}
ul{padding-left:1.35em;margin-top:8px}
li+li{margin-top:5px}
summary{cursor:pointer;list-style:none;gap:16px;padding:16px 20px;border-radius:inherit}
summary::-webkit-details-marker{display:none}
summary:hover{background:#f4f9f9}
summary .expand{margin-left:auto;flex-shrink:0}
.expand:before{content:'+';display:block;color:var(--accent);font-size:22px;line-height:1}
details[open] .expand:before{content:'−'}
.config summary{font-weight:600}
dl{padding:0 20px 12px}
dl div{display:grid;grid-template-columns:minmax(145px,22%) 1fr;gap:14px;border-top:1px solid #e5ebf0;padding:10px 0}
dt{font-weight:650}
dd{color:#3a4d60}
.toolbar,.toolbar div{gap:7px;flex-wrap:wrap}
.toolbar{justify-content:space-between;margin:18px 0}
button{font:inherit;font-size:14px;line-height:1.3;font-weight:600;cursor:pointer;border-radius:24px;color:var(--dim);padding:10px 14px;background:white;border:1px solid var(--line)}
button span{margin-left:4px;font-size:12px}
button[aria-pressed=true]{background:#164963;color:white;border-color:#164963}
button:hover{border-color:#164963}
#toggle{border:0;color:var(--accent);background:none}
.trial{margin-top:10px}
.trial[open]{border-color:#90bbb7}
.subject{width:27%;flex-shrink:0}
.subject h3{margin:3px 0;font-size:16px}
.kicker,.source{font-size:13px}
.kicker{font-weight:650}
.results{display:grid;grid-template-columns:repeat(var(--models),minmax(0,1fr));flex:1;gap:10px;text-align:center}
.cell{display:flex;flex-direction:column;align-items:center;gap:4px}
.cell strong,.measure{font-size:13px}
.tag{display:inline-block;font-weight:650;line-height:1.5;padding:3px 12px;border-radius:7px;font-size:13px;background:#e9eef3;color:#475668}
.pass{color:#00655a;background:#d9f3eb}
.fail{color:#a13922;background:#ffebe5}
.uncertain{color:#76510b;background:#fff1cd}
.measure{color:var(--dim)}
.notes p:not(:empty){padding:0 20px 12px}
figure{margin:0 16px 16px;background:#f5f8fa;padding:14px;border-radius:10px}
figcaption{color:var(--dim);font-size:13px;margin-bottom:10px}
.plot>div{display:grid;grid-template-columns:22% 1fr;align-items:center;gap:6px;font-size:12px;margin-top:4px}
.lane,.scale{position:relative;height:18px}
.scale span{position:absolute;color:var(--dim);font-size:11px;white-space:nowrap}
.lane{background:#e3ebf0;border-radius:3px}
.lane i{position:absolute;background:#386aa1;top:2px;bottom:2px;min-width:1px;border-radius:2px}
.caller i{background:#008472}
.recorded i{background:#785fb5}
.plot{print-color-adjust:exact;-webkit-print-color-adjust:exact}
.original{min-width:665px}
.original td:not(:last-child){white-space:nowrap}
.original td:last-child,.original th:last-child{text-align:left;width:44%}
.columns{display:grid;grid-template-columns:1fr 1fr;gap:42px;border-top:1px solid var(--line);padding:22px 0 50px}
.columns ul{font-size:14px;color:#384e61}
.sr{position:absolute;clip:rect(0 0 0 0);width:1px;height:1px;overflow:hidden}
[hidden]{display:none!important}
@media(max-width:900px){
 .observations{grid-template-columns:repeat(2,minmax(0,1fr))}
 .wrap{padding:0 18px}
 section{padding-top:28px}
 .trial summary{display:grid;grid-template-columns:1fr auto;gap:12px}
 .subject{width:auto}
 .results{grid-column:1/-1;grid-row:2;grid-template-columns:repeat(auto-fit,minmax(120px,1fr));text-align:left}
 .cell{align-items:flex-start}
 .columns{grid-template-columns:1fr;gap:24px}
}
@media screen and (max-width:825px){
 table,.original,tbody{display:block;min-width:0}
 thead{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0,0,0,0)}
 tbody tr{display:grid;grid-template-columns:1fr 1fr;align-items:center;gap:12px 8px;padding:16px}
 tbody tr:first-child{border-top:0}
 tbody th:first-child,tbody td{padding:0}
 .retest-section th{grid-column:1/-1}
 #speed-retest .scores th[scope="row"]{width:auto;padding:0}
 #speed-retest .scores td{padding:0}
 #speed-retest .scores td:last-child{grid-column:1/-1}
 .retest-section details tr{grid-template-columns:1fr;text-align:left}
 .retest-section details td{display:grid;grid-template-columns:36% minmax(0,1fr);gap:10px}
 td[data-label]:before{content:attr(data-label);font-size:12px;font-weight:600;color:var(--dim);display:block}
 .latency>small{margin-left:7px;display:inline-block}
 .original tr{grid-template-columns:repeat(3,minmax(0,1fr));font-size:14px}
 .original td:last-child,.original th{width:auto;grid-column:1/-1}
 .original td:last-child{color:var(--dim)}
 .original td:not(:last-child){white-space:normal}
}
@media(max-width:540px){
 .observations>div{padding:11px}
 .observations b{font-size:18px}
 .recording th{grid-column:1/-1}
 figure{margin:0 8px 12px;padding:10px}
 .plot>div{grid-template-columns:28% 1fr;font-size:10px}
 .scale span{font-size:9px}
 .scale span:nth-child(even){display:none}
 .wrap{padding:0 14px}
 nav{justify-content:space-between;gap:6px}
 a,.mast{font-size:12px}
 header p{font-size:15px}
 h1{margin-top:24px}
 .findings,summary{padding:14px}
 button{padding:9px 10px}
 dl{padding:0 14px 10px}
 dl div{grid-template-columns:1fr;gap:4px}
 .results{grid-template-columns:repeat(2,minmax(0,1fr))}
 .notes p:not(:empty){padding:0 14px 12px}
}
@media print{
 @page{margin:13mm}
 html{font-size:10pt;background:#fff;print-color-adjust:exact}
 .wrap{padding:0}
 header,header p,.mast b,.mast{background:white;color:var(--ink)}
 h1{font-size:21pt;margin:10pt 0}
 h2{font-size:15pt;break-after:avoid}
 section{padding-top:16pt}
 nav,.toolbar,.hint,.expand{display:none}
 .scroll{overflow:visible}
 table,.original{min-width:0;font-size:9pt}
 th,td,th:first-child{padding:6pt!important;position:static!important}
 .scores b{font-size:11pt}
 .mast{padding-top:0}
 .trial,li,tr,.findings{break-inside:avoid}
 .trial summary{display:flex}
 .subject{width:25%}
 .results{grid-template-columns:repeat(var(--models),minmax(0,1fr))}
 .cell{align-items:center;text-align:center}
 .cell strong,.measure,.measure small,.tag{font-size:8pt}
 summary{padding:9pt}
 dl div{padding:5pt 0}
}
"""

SCRIPT = """
const trials = [...document.querySelectorAll('.trial')];
const toggle = document.querySelector('#toggle');
const visible = () => trials.filter(t => !t.hidden);
const update = () => {
  toggle.textContent = visible().every(t => t.open) ? '모두 접기' : '모두 펼치기';
};
document.querySelector('.toolbar').hidden = false;
for (const button of document.querySelectorAll('[data-filter]')) {
  button.addEventListener('click', () => {
    const kind = button.dataset.filter;
    for (const b of document.querySelectorAll('[data-filter]')) b.setAttribute('aria-pressed', b === button);
    for (const t of trials) t.hidden = kind !== 'all' && t.dataset.kind !== kind;
    document.querySelector('#counter').textContent = '사례 ' + visible().length + '건 표시';
    update();
  });
}
for (const t of trials) t.addEventListener('toggle', update);
toggle.addEventListener('click', () => {
  const show = !visible().every(t => t.open);
  visible().forEach(t => { t.open = show; });
});
let saved = [];
window.addEventListener('beforeprint', () => {
  saved = [...document.querySelectorAll('details')].map(t => [t, t.open, t.hidden]);
  for (const [t] of saved) { t.open = true; t.hidden = false; }
});
window.addEventListener('afterprint', () => {
  for (const [t, open, hidden] of saved) { t.open = open; t.hidden = hidden; }
});
"""


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.write_text(render(json.loads(args.input.read_text(encoding="utf-8"))), encoding="utf-8")
