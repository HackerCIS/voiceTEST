"""Render an offline comparison of mode 02 configurations, including repeat trials.

Usage: python scripts/render_openai_report.py input.json output.html
Only anonymized case labels, timing data and reviewed notes should be supplied.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from statistics import median

if __package__:
    from . import render_turn_report as ui
else:
    import render_turn_report as ui

LABELS = {
    "normal": "일반 발화",
    "pause": "이어 말하기",
    "backchannel": "맞장구 무시",
    "interrupt": "끼어들기 수용",
}


def timing(rows, kind):
    metric = "stopMs" if kind == "interrupt" else "latencyMs"
    values = [
        row[metric] for row in rows if row.get(metric) is not None
        and row["verdict"] in ui.EVALUABLE
        and (kind != "interrupt" or row["verdict"] == "pass")
    ]
    return (ui.ms(median(values)) if values else "—"), len(values)


def scores(profiles, cases, groups, choice, *, historical=False):
    def time_cell(label, rows, kind):
        value, n = timing(rows, kind)
        return f'<td class="latency" data-label="{label}"><b>{value}</b><small>n = {n}</small></td>'

    headers = ["구성", LABELS["normal"], "응답 중앙값", LABELS["pause"],
               LABELS["backchannel"], LABELS["interrupt"], "중단 중앙값"]
    heading = "".join(f'<th scope="col">{s}</th>' for s in headers)
    body = []
    for profile in profiles:
        mode = profile["id"]
        selected = mode == choice
        tag = ""
        if selected:
            tag = ' <span class="tag">이전 선택</span>' if historical else ' <span class="tag pass">선택</span>'
        cells = [f'<th scope="row">{ui.text(profile["name"])}{tag}</th>']
        for kind, label in LABELS.items():
            rows = [r for c in cases if c["kind"] == kind for r in groups[mode, c["id"]]]
            cells.append(f'<td data-label="{label}">{ui.points(rows)}</td>')
            if kind == "normal":
                cells.append(time_cell("응답 중앙값", rows, kind))
            if kind == "interrupt":
                cells.append(time_cell("중단 중앙값", rows, kind))
        css = ' class="selected"' if selected and not historical else ""
        body.append(f'<tr{css}>{"".join(cells)}</tr>')
    return f"""<div class="pane scroll" role="region" tabindex="0" aria-label="구성별 성적표">
      <table class="scores"><thead><tr>{heading}</tr></thead><tbody>{''.join(body)}</tbody></table>
    </div>"""


def evidence(row):
    fields = []
    for key, label in (("latencyMs", "응답"), ("stopMs", "중단"), ("nextAudioMs", "다음 음성")):
        value = row.get(key)
        if value is not None:
            number = ui.ms(abs(value))
            fields.append(f"{label} {number}" if value >= 0 else f"{label} {number} 일찍 시작")
    return " · ".join(fields)


def case_panel(case, number, profiles, groups):
    kind = case["kind"]
    cells, notes, tracks, recordings = [], [], [], {}
    for profile in profiles:
        name = str(profile["name"])
        rows = groups[profile["id"], case["id"]]
        if len(rows) == 1:
            badge, measure = ui.verdict(rows[0]), evidence(rows[0])
        else:
            badge = ui.points(rows)
            measure = f"총 {len(rows)}회"
            if kind != "backchannel":
                value, n = timing(rows, kind)
                if n:
                    measure += f'<br>{"중단" if kind == "interrupt" else "응답"} 중앙값 {value}'
        cells.append(f'<div class="cell"><strong>{ui.text(name)}</strong>{badge}'
                     f'<span class="measure">{measure}</span></div>')
        for i, row in enumerate(rows, 1):
            run = f"{name} · {i}회차" if len(rows) > 1 else name
            notes.append(f'<div><dt>{ui.text(run)}</dt><dd>{ui.verdict(row)} '
                         f'{evidence(row)}<p>{ui.text(row.get("note"))}</p></dd></div>')
            if row.get("activity"):
                track_id = len(tracks)
                tracks.append({"id": track_id, "name": run})
                recordings[track_id, case["id"]] = row
    chart = ui.timeline(case, tracks, recordings) if tracks else ""
    return f"""
    <details class="trial pane" data-kind="{kind}">
      <summary>
        <div class="subject"><span class="kicker">{number:02} &ensp; {LABELS[kind]}</span>
          <h3>{ui.text(case["label"])}</h3><span class="source">{ui.text(case.get("source"))}</span>
        </div>
        <div class="results">{''.join(cells)}</div><span class="expand" aria-hidden="true"></span>
      </summary>
      <div class="notes"><p>{ui.text(case.get("detail"))}</p>{chart}<dl>{''.join(notes)}</dl></div>
    </details>"""


def render(data: dict) -> str:
    profiles, cases = data["profiles"], data["cases"]
    choice = data.get("choice")
    kinds = {c["id"]: c["kind"] for c in cases}
    groups = {(p["id"], c["id"]): [] for p in profiles for c in cases}
    if not groups or len(groups) != len(profiles) * len(cases):
        raise ValueError("Expected unique, non-empty profile and case IDs")
    if choice is not None and choice not in {p["id"] for p in profiles}:
        raise ValueError("Unknown choice")
    for row in data["rows"]:
        key = row["mode"], row["id"]
        if (key not in groups or row["verdict"] not in ui.VERDICTS
                or row.get("kind", kinds[row["id"]]) != kinds[row["id"]]):
            raise ValueError(f"Unknown or inconsistent result: {key}")
        groups[key].append(row)
    for runs in groups.values():
        if not runs:
            runs.append({"verdict": "missing"})
    rows = [r for runs in groups.values() for r in runs]
    held = sum(r["verdict"] == "uncertain" for r in rows)
    missing = sum(r["verdict"] == "missing" for r in rows)
    filters = "".join(
        f'<button type="button" data-filter="{k}" aria-pressed="false">{label} '
        f'<span>{list(kinds.values()).count(k)}</span></button>'
        for k, label in LABELS.items() if k in kinds.values()
    )
    descriptions = "".join(
        f'<div><dt>{ui.text(p["name"])}</dt><dd>{ui.text(p["description"])}</dd></div>' for p in profiles
    )
    panels = "".join(case_panel(c, i, profiles, groups) for i, c in enumerate(cases, 1))
    retest_links, latest = ui.retests(data)
    previous = "이전 " if latest else ""
    title = ui.text(data.get("title") or "02 OpenAI Realtime 구성별 비교")
    return f"""<!doctype html>
<html lang="ko"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'">
<title>{title}</title>
<style>:root{{--models:{len(profiles)}}}{ui.STYLE}
.notes dd p:not(:empty){{padding:4px 0 0}} .notes dd{{color:var(--ink)}}
.cell meter{{margin-top:1px}} .cell b{{font-size:16px}} .cell b span{{color:var(--dim);font-size:13px}}
.config h3{{padding:18px 20px 12px}}
@media screen and (max-width:825px){{.scores th{{grid-column:1/-1}} .scores tbody tr{{gap:16px 6px}}}}
</style></head><body>
<header><div class="wrap">
  <div class="mast"><b>VOICE LAB &nbsp; / &nbsp; 02</b><span>{ui.text(data.get('date'))}</span></div>
  <h1>{title}</h1>
  <p>{"이전 시험 · " if latest else ""}구성 {len(profiles)}종 · 발화 사례 {len(cases)}개 · 반복을 포함한 시험 {len(rows)-missing}회</p>
  <nav aria-label="보고서 목차">{retest_links}
    <a href="#scores">{previous}구성별 결과</a>
    <a href="#cases">{previous}사례별 판정</a><a href="#methods">{previous}측정 기준</a></nav>
</div></header>
<main class="wrap">
{latest}
  <section id="scores"><h2>{previous}구성별 결과</h2>
    <p>각 항목은 <b>통과 횟수 / 판정 가능한 횟수</b>입니다. 판정 보류 {held}회와 미측정 {missing}건은 분모에서 제외했습니다.</p>
    {scores(profiles, cases, groups, choice, historical=bool(latest))}
    <p class="foot">응답은 일반 발화가 끝난 뒤 첫 AI 음성까지 걸린 시간입니다. 중단은 끼어들기가 수용됐을 때 AI가 말을 멈출 때까지 걸린 시간입니다.
    각 중앙값 아래의 n은 계산에 사용한 측정 횟수입니다. 1,000 ms는 1초입니다.</p>
    <div class="findings"><h3>주요 관찰</h3>{ui.bullet_list(data["findings"])}</div>
    <div class="pane config"><h3>시험한 설정</h3><dl>{descriptions}</dl></div>
  </section>
  <section id="cases"><h2>{previous}사례별 판정</h2>
    <p class="hint">사례를 누르면 회차별 판정과 측정값을 볼 수 있습니다.</p>
    <div class="toolbar" hidden>
      <div role="group" aria-label="사례 유형 필터">
      <button type="button" data-filter="all" aria-pressed="true">전체 <span>{len(cases)}</span></button>{filters}</div>
      <button type="button" id="toggle">모두 펼치기</button>
      <span class="sr" role="status" id="counter"></span>
    </div>{panels}
  </section>
  <section id="methods"><h2>{previous}측정 기준</h2>
    {ui.bullet_list(data["methods"])}
    <p class="foot"><a style="color:#244f95" href="comparison.html">AA 실서버와 다른 모델 비교</a> · <a style="color:#244f95" href="openai-turns.csv">회차별 측정값 CSV</a></p>
    <p class="foot" style="padding-bottom:42px">같은 사례를 여러 번 시험한 경우 각 회차를 따로 집계했습니다.
    반복이 많은 사례의 영향이 더 크므로 구성마다 사례와 횟수가 같은지 함께 확인하세요.</p>
  </section>
</main><script>{ui.SCRIPT}</script>
</body></html>"""


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.write_text(render(json.loads(args.input.read_text(encoding="utf-8"))), encoding="utf-8")
