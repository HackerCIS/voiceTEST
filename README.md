# Voice Model Comparison Lab

[시니어콜 최종 점검 보고서](output/voice-benchmark/final-report.html)에서 모델별 결과, 02 최적화 전후, 04 전화 측정값과 AA 실서버 녹음 관찰을 볼 수 있습니다. 오프라인에서 열 수 있으며, 프로젝트 루트에서 `python scripts/render_final_report.py`로 익명화한 자료를 다시 집계할 수 있습니다.

[MAGO 끼어들기 추가 후 비교](output/voice-benchmark/bargein-comparison.html)에서는 2026-12-29에 같은 합성 음원으로 01·02·03·09를 다시 잰 결과를 볼 수 있습니다.

같은 브라우저 화면에서 음성 대화 모델을 비교하고, ClawOps 실제 전화도 테스트하는 FastAPI 프로젝트입니다.

| 버튼 | 음성·턴 제어 | 답변 생성 |
|---|---|---|
| ElevenLabs | ElevenLabs Agent | 현재 Agent 설정 LLM |
| OpenAI Realtime | OpenAI Realtime | `gpt-realtime-2.1` |
| ElevenLabs + OpenAI | ElevenLabs Agent | FastAPI 프록시를 통한 `gpt-5.4` |
| ClawOps Phone | ClawOps 070 전화 | OpenAI Realtime |
| LiveKit Phone | ClawOps SIP → LiveKit | 기존 LiveKit Agent 워커 |
| GPT-Live Phone | ClawOps SIP → LiveKit | GPT-Live 워커 |
| v4 Turbo / v4 | ElevenLabs Scribe + Eleven v4 Turbo / v4 | OpenAI |
| MAGO Sohri | Sohri Realtime WebRTC | MAGO 시나리오 |

화면에는 연결 시간, 평균 응답 지연, 사용자 턴 수와 OpenAI Realtime 토큰 사용량이 표시됩니다.
브라우저 음성 모드의 턴별 응답 지연은 누적·비교할 수 있습니다. 04 ClawOps 전화는 휴대폰으로 대화하고, 최적화 설정에서 서버가 관찰한 응답·중단 시간을 표시합니다.

## 1. 환경 변수

필요한 변수는 기존 `.env`와 [.env.example](./.env.example)에 선언되어 있습니다. API 키는 브라우저로 전달되지 않습니다.

### 09 · MAGO Sohri Realtime

1. 서버의 `.env`에 MAGO에서 발급받은 `SOHRI_API_KEY`를 넣고 서버를 시작합니다. 09만 사용할 때는 이 키 하나면 됩니다.
2. localhost 또는 HTTPS에서 **09 MAGO Sohri**를 선택합니다. 주소 끝에 `#sohri`를 붙이면 09가 선택된 상태로 열립니다. 시나리오와 음색은 연결 전에 고릅니다. 기본은 **자유 대화**와 **메인 여성**입니다. 목록 조회가 실패하면 자유 대화와 서버 기본 음색으로 연결을 시도할 수 있습니다.
3. **대화 시작**을 누르고 마이크를 허용합니다. 기본적으로 AI가 먼저 인사합니다. AI가 말하는 중에 말하면 AI가 멈추고 듣습니다. **AI 응답 중단**으로 직접 멈추거나 공통 테스트 문장을 보낼 수도 있습니다.
4. **시나리오 설명과 발화 감지 설정**에서 먼저 말할 사람과 발화 감지 시간을 바꿀 수 있습니다. 기본값은 최소 발화 0.3초, 종료 무음 1.5초, 최대 대기 7초입니다. 말하는 도중에 끊기면 종료 무음을 늘리고, 답이 느리면 줄여 보세요. 종료 무음은 두 음성 입력 방식에 모두 적용됩니다. 최소 발화는 Conformer에서 효과를 확인하지 못했습니다(5초로 설정해도 3.3초 발화에 답했습니다).

#### 09 대화 방식과 끼어들기

연결하기 전에 **대화 방식**을 고릅니다. MAGO는 이 값을 최초 SDP 연결 URL로만 받으므로 통화 중에는 바꿀 수 없습니다.

| 메뉴 | `POST /api/sohri/connect` 쿼리 | 동작 |
|---|---|---|
| 끼어들기 가능 · Conformer (화면 기본값) | `speechInput=conformer&bargeInEnabled=true` | AI가 말하는 중에도 듣고, 사용자가 말하면 MAGO가 답변을 멈춤 |
| 번갈아 말하기 · Conformer | `speechInput=conformer` | 말하는 동안 실시간 자막 표시 |
| 번갈아 말하기 · 기존 EPD | 생략 | 이전과 같은 반이중 방식 |

- 화면의 **적용됨** 표시는 요청값이 아니라 `session.created`의 `session.sohri`를 따릅니다. 다른 방식으로 연결되면 실제 방식을 알려 줍니다.
- 중간 전사(`sohri.input_audio_transcription.partial`)는 같은 `item_id`의 자막을 통째로 바꿉니다. 최종 전사 뒤에 늦게 온 중간 전사는 버립니다.
- 끼어들어도 마이크를 끄거나 중단 요청을 보내지 않습니다. `sohri.tts_stream_aborted`가 오면 듣기 상태로 바꾸고, 멈춘 답변에 **말하는 중 멈춤**을 표시합니다. 이 이벤트는 `response.done`(completed) 뒤에 올 수도 있습니다.
- **제약:** 사용자 전사가 확정된 뒤 AI 음성이 시작되기 전(**생성 중**, 약 2~4초)에 시작한 말은 MAGO가 놓칠 수 있습니다. 이때 `response.cancel`을 보내도 그 발화는 전사되지 않았습니다(2026-12-29 확인).

서버는 문서에 있는 두 옵션과 값만 MAGO로 전달하고, 나머지는 400으로 거절합니다.

재생 시험에서는 `plan.json`에 `"sohriInput": "barge_in"`(`conformer`, `epd`)과 `"sohriEndSilence": 1.5`를 지정합니다. 설정별 결과 폴더(`bi1`, `bi2`, `epd1` 등)와 `trials.json`을 비공개 폴더에 모아 `python -m scripts.bargein_compare ~/private/bargein output/voice-benchmark`로 집계합니다. 02의 맞장구 개선 전 결과는 `oa01`·`oa02`, 개선 후는 `oa1`·`oa2`에 두고, 추가로 재생한 한 마디 맞장구와 짧은 요청은 `short.json`에 적습니다. 첫 번째 인자를 빼면 저장된 [CSV](output/voice-benchmark/bargein-comparison.csv)로 보고서만 다시 만듭니다. 보고서 본문은 이번 결과에 맞춰 쓴 글이므로 새 자료로 바꾸면 `scripts/bargein_report.html.in`도 고치세요.

FastAPI는 `GET /api/sohri/options`로 시나리오·음색을 조회하고 `POST /api/sohri/connect`로 SDP를 교환합니다. 이후 음성과 `oai-events`는 브라우저와 Sohri가 직접 주고받습니다. 070 전화, OpenAI, ElevenLabs를 거치지 않습니다. 시나리오가 종료되면 마지막 음성의 재생 시간이 지난 뒤 연결을 닫습니다. 다시 시작하면 새 대화가 열립니다.

**Conformer STT 자막 비교**는 기본적으로 꺼져 있습니다. 선택하면 같은 마이크 음성을 별도 MAGO Conformer WebSocket에도 보냅니다. 브라우저가 16kHz 모노 PCM16으로 변환해 무음까지 20ms 단위로 전송합니다. 비교 자막은 Sohri에 다시 입력하지 않으며 응답 시간 측정에도 사용하지 않습니다. 별도 키는 필요 없습니다.

실제 연동 시험에서 Sohri가 가이드에 없는 `sohri.analysis.*` 이벤트(감정, 치매, 우울, 바이오마커 관련 이름)도 보냈습니다. 이 앱은 해당 이벤트를 무시하며 분석 결과를 표시하거나 저장하지 않습니다. 실제 참여자 음성을 사용하기 전에 MAGO 측의 분석·보관 범위를 확인하세요.

### ElevenLabs 현재 Agent

```dotenv
ELEVENLABS_AGENT_ID=agent_xxx
ELEVENLABS_API_KEY=sk_xxx
```

`ELEVENLABS_API_KEY`는 Agent의 `Security → Enable authentication`을 켠 경우 필요합니다.

### OpenAI 공통 설정

```dotenv
OPENAI_API_KEY=sk-proj-xxx
OPENAI_PROJECT_ID=proj_xxx
OPENAI_ORG_ID=org_xxx
```

Project 전용 API key라면 `OPENAI_PROJECT_ID`와 `OPENAI_ORG_ID`는 대개 생략할 수 있습니다. 여러 organization/project를 쓰는 legacy key라면 입력합니다.

### OpenAI Realtime

```dotenv
OPENAI_REALTIME_MODEL=gpt-realtime-2.1
OPENAI_REALTIME_VOICE=cedar
OPENAI_REALTIME_TRANSCRIPTION_MODEL=gpt-transcribe
OPENAI_REALTIME_LANGUAGE=ko
# 기본 프롬프트는 app/prompts/anbu_realtime.py (인·아웃 별도). 필요 시만 오버라이드
# OPENAI_REALTIME_INSTRUCTIONS=
```

전체 기본 프롬프트는 `.env.example`에 들어 있습니다. FastAPI가 표준 OpenAI
key로 단기 client secret을 발급하고, 브라우저는 그 secret으로 OpenAI Realtime
WebRTC에 연결합니다. 서버의 `session.created` 준비 완료 이벤트를 받은 뒤 브라우저가
`response.create`를 한 번 보내 AI의 첫 안부 인사를 생성합니다. 첫 인사가 끝날 때까지
마이크 입력을 잠시 멈춰 VAD가 첫 응답을 끊지 않도록 합니다. 표준 API key는 브라우저에
노출되지 않습니다.

#### 02 턴 감지와 끼어들기

[02 설정별 재시험 보고서](output/voice-benchmark/openai-turns.html)에서 같은 발화를 비교할 수 있습니다. 대화 시작 전에 다음 설정 중 하나를 선택합니다. 브라우저 초기값은 **맞장구 구분 · 짧은 무음 감지**와 **끼어들 때 빠른 중단**입니다. API에서 `profile`을 생략하면 기존 자동 응답 방식이 유지됩니다.

| 메뉴 | API의 `profile` | 턴 감지 설정 |
|---|---|---|
| 기본 · 자동 | `auto` | auto |
| 기본 · 길게 기다리기 | `low` | low |
| 맞장구 구분 · 짧은 무음 감지 | `adaptive_server` | Server VAD · 무음 120 ms, 앞쪽 여유 300 ms, 임계값 0.45 |
| 맞장구 구분 · 자동 | `adaptive` | Semantic VAD · auto |
| 맞장구 구분 · 빠른 응답 | `adaptive_high` | high |
| 맞장구 구분 · 길게 기다리기 | `adaptive_low` | low |

기본 모드는 OpenAI의 자동 중단과 자동 응답을 사용합니다. 맞장구 구분 모드는 두 옵션을 끄고 브라우저가 응답 시점을 정합니다. 첫 인사 이후 AI 음성이 재생되는 동안 서버 VAD를 잠시 끄고 마이크 음량을 20 ms 간격으로 봅니다. 발화 뒤 480 ms 동안 조용하면 전사로 맞장구와 새 요청을 구분합니다. **끼어들 때 빠른 중단**을 끄면 620 ms 이상 이어진 말에 바로 중단합니다. AI 재생이 끝나면 연결할 때 받은 감지 설정을 복원합니다.

**짧은 무음 감지**에서 120 ms는 발화를 나누는 데 쓰는 무음 길이입니다. 브라우저가 종료 이벤트를 받는 데는 전송과 처리 시간도 걸립니다. 재생 중이 아닌 짧은 단답(추정 길이 700 ms 미만)이나 보류 후 이어진 말에는 전사를 기다리지 않고 응답을 요청합니다. 나머지는 한국어 종결 표현을 확인한 뒤 미완성으로 보이면 마지막 소리 후 최대 2.6초까지 기다립니다. 전사가 도착하지 않으면 발화 확정 1.25초 뒤에 응답을 요청합니다. 짧은 머뭇거림이나 여러 번 쉬는 발화, 전사 오류에서는 너무 일찍 답할 수 있습니다.

**끼어들 때 빠른 중단**은 맞장구 구분 모드에서 기본으로 켜집니다. "그래요"와 "잠깐만요"는 길이가 비슷해 소리만으로 구분할 수 없습니다. 그래서 전사가 나올 때까지 되돌릴 수 있는 단계로 양보합니다.

| 단계 | 조건 | 동작 |
|---|---|---|
| 낮추기 | 강한 음성 460 ms 또는 전체 620 ms | AI 음성을 35%로 낮추고 계속 말함 |
| 일시정지 | 강한 음성 760 ms 또는 전체 900 ms | 소리를 멈추고 그 위치를 기억함. 서버 답변은 취소하지 않음 |
| 취소 | 소리가 난 시간의 합 2초, 또는 전사가 맞장구가 아닐 때 | 답변을 취소하고 새 요청에 응답함 |
| 복귀 | 전사가 맞장구일 때 | 음량을 되돌리고 멈춘 위치부터 이어 말함 |

강한 음성은 −30 dBFS 이상인 표본을 20 ms 간격으로 10번 이상 관찰한 구간입니다. 멈춘 만큼 재생이 늦어지므로 서버의 재생 종료 이벤트보다 그만큼 더 기다린 뒤 일반 턴 감지로 돌아갑니다. 전사에 글자가 없는 짧은 소리(기침 등)는 무시합니다. 전사를 기다리는 동안 이어진 말은 따로 확정해 판정합니다. 짧게 동의하는 말이 영어로 전사된 경우도 확인합니다. "그래요?"는 반응으로 보고 넘기지만 "네?", "그렇지?", "맞아요?"는 질문으로 처리합니다.

- 겹친 말의 전사는 최대 2.5초까지 기다립니다. 그때까지 오지 않으면 새 요청으로 처리합니다.
- "그만"처럼 0.76초보다 짧은 요청에는 소리를 먼저 낮추고, 전사가 나온 뒤에 멈춥니다.
- 이 단계는 02에만 적용됩니다. 04 전화는 아래 설명처럼 460 ms·620 ms에 바로 중단합니다.

[끼어들기 재시험 CSV](output/voice-benchmark/interrupt-retest.csv)는 브라우저 출력과 원격 수신을 분리해 기록합니다. 재시험 시 `openaiProfile`을 `adaptive`로 두고 `quickInterrupt`를 각각 `false`, `true`로 설정합니다. 같은 사례의 결과를 비공개 폴더의 `base1`, `quick1`, `base2`, `quick2` 등에 모아 `python scripts/interrupt_retest.py ~/private/paired output/voice-benchmark`로 집계합니다. 명령은 재시험 영역과 CSV를 새 수치로 갱신하며 과거 시험은 유지합니다.

[일반 응답 재시험 CSV](output/voice-benchmark/speed-retest.csv)는 일반 발화가 끝난 시점부터 브라우저에서 AI 음성이 실제로 나오기까지의 시간과 구간별 소요 시간을 기록합니다. `freshSession`과 `quickInterrupt`를 모두 `true`로 두고 `adaptive`와 `adaptive_server`를 같은 사례로 비교합니다. 비공개 폴더의 `base1`·`short1`, `base2`·`short2`에 각 15개 사례를, `base3`·`short3`에 일반 발화 4개를 모았습니다. `scripts.speed_retest.export`는 두 HTML과 요약 JSON, CSV를 갱신합니다. 새 시험에서는 수치를 확인한 뒤 설명과 선택 설정을 지정합니다.

```python
from pathlib import Path
from scripts.speed_retest import export

export(Path("~/private/paired").expanduser(), Path("output/voice-benchmark"), "short", {
    "selected": "candidate",  # 기존 설정 유지 시 "base"
    "intro": "두 설정에서 같은 일반 발화와 말차례를 비교했습니다.",
    "notes": ["두 설정에서 빠른 중단을 켰습니다."],
})
```

브라우저의 음량 조절은 02 전용입니다. 04는 같은 감지 기준을 전화 음성에 적용하고 ClawOps 재생 대기열을 비웁니다. AA 서버와 05·06에는 적용되지 않습니다. 전사, 음량, 배경 소음과 탭의 실행 상태에 영향을 받습니다. 재생 시험에서는 `plan.json`에 `"openaiProfile": "adaptive"`처럼 프로필을 지정합니다. 검토된 재시험 자료는 다음 명령으로 다시 출력할 수 있습니다.

```bash
python scripts/render_openai_report.py output/voice-benchmark/openai-turns.json output/voice-benchmark/openai-turns.html
```

### ElevenLabs Agent + OpenAI GPT-5.4

```dotenv
ELEVENLABS_OPENAI_AGENT_ID=agent_hybrid_xxx
OPENAI_LLM_MODEL=gpt-5.4
OPENAI_LLM_INSTRUCTIONS="당신은 ElevenLabs 음성 에이전트의 대화를 담당하는 GPT-5.4입니다. ..."
CUSTOM_LLM_SHARED_SECRET=충분히_긴_임의의_비밀값
PUBLIC_BASE_URL=https://your-domain-or-ngrok.app
```

OpenAI Platform에 저장한 Prompt를 사용한다면 다음 값도 입력합니다.

```dotenv
OPENAI_PROMPT_ID=pmpt_xxx
OPENAI_PROMPT_VERSION=1
OPENAI_PROMPT_VARIABLES_JSON={"brand":"Example"}
```

전체 기본 프롬프트는 `.env.example`에 들어 있습니다. 서버는
`OPENAI_LLM_INSTRUCTIONS`를 GPT-5.4의 `instructions`로 설정하고, ElevenLabs
Agent가 보내는 대화 내역은 그대로 전달합니다. Prompt ID는 OpenAI Platform에
저장된 Prompt를 추가로 사용할 때만 입력합니다.

## 2. Hybrid Agent 한 번만 설정하기

현재 Agent와 hybrid 구성을 동시에 보존하려면 ElevenLabs에서 현재 Agent를 복제합니다.

1. 복제한 Agent의 ID를 `ELEVENLABS_OPENAI_AGENT_ID`에 입력합니다.
2. 복제 Agent의 LLM에서 `Custom LLM`을 선택합니다.
3. API 형식은 `Responses API`를 선택합니다.
4. Server URL을 `https://공개주소/v1/responses`로 설정합니다. ElevenLabs UI가
   선택한 API 형식에 따라 `/responses`를 자동으로 덧붙이는 경우에는
   `https://공개주소/v1`을 입력합니다. 프록시는 호환성을 위해
   `/v1/responses`와 `/responses`를 모두 받습니다.
5. Model ID는 `gpt-5.4`로 설정합니다. 서버에서도 `OPENAI_LLM_MODEL` 값으로 강제됩니다.
6. API key에는 `.env`의 `CUSTOM_LLM_SHARED_SECRET`과 동일한 값을 Secret으로 등록합니다.
7. Agent를 Publish합니다.

ElevenLabs 서버가 Custom LLM을 호출하므로 localhost 주소는 사용할 수 없습니다. 로컬 실험에서는 FastAPI 실행 후 ngrok 같은 터널을 사용할 수 있습니다.

모드 07과 08은 에이전트를 쓰지 않습니다. 둘 다 ElevenLabs `scribe_v2`가 한국어로 받아 적고, OpenAI가 같은 프롬프트로 답을 씁니다. 07은 Eleven v4 Turbo(`eleven_v4_turbo`) 웹소켓이 읽고, 08은 Eleven v4(`eleven_v4`) HTTP 대화 API가 읽습니다. 필요한 값은 `ELEVENLABS_API_KEY`, `ELEVENLABS_V4_VOICE_ID`, `OPENAI_API_KEY`입니다. 문장 프롬프트는 `app/prompts/v4_turbo.txt`입니다.

```bash
ngrok http 8000
```

출력된 HTTPS 주소를 `PUBLIC_BASE_URL`과 ElevenLabs Custom LLM Server URL에 사용합니다. `CUSTOM_LLM_SHARED_SECRET`은 외부인이 프록시를 OpenAI 무단 호출용으로 쓰지 못하게 막습니다.

## 3. 실행

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

**ClawOps Phone**도 사용하려면 같은 가상환경에서 전화용 패키지를 추가로 설치합니다.

```bash
.venv/bin/python -m pip install -r requirements-clawops.txt
.venv/bin/python -m uvicorn app.main:app --reload
```

<http://127.0.0.1:8000>을 열고 모드 버튼을 선택한 뒤 `대화 시작`을 누릅니다.

설정 상태 확인:

```bash
curl http://127.0.0.1:8000/api/health
```

테스트:

```bash
pip install -r requirements-dev.txt
pytest -q
node --test tests/*.test.mjs
```

## 4. 응답 레이턴시 비교 화면

1. 엔진을 선택하고 **대화 시작**을 누릅니다.
2. 마이크로 질문하거나 **공통 테스트 문장**을 보냅니다. 문장은 엔진을 바꿔도 유지됩니다.
3. **첫 음성 응답까지**에서 대기 시간을 실시간으로 확인합니다. 첫 음성 시작 신호가 오면 측정값이 확정됩니다.
4. 대화를 종료하고 다른 엔진에서 같은 질문을 반복합니다. **모델별 응답 지연**에 평균·최근·중앙값·P95·표본 수가 누적됩니다.
5. **턴별 측정 기록**에서 최근 20개를 확인하거나 **JSON 내보내기**로 전체 기록을 저장합니다. 초기화는 대화 종료 후 가능하며 **되돌리기**로 복구할 수 있습니다.

측정은 브라우저의 단조 시계인 `performance.now()`를 사용합니다. 입력 기준이 다른 값은 별도 탭에서 집계합니다.

| 비교 탭 | 시작 시점 | 끝 시점 |
|---|---|---|
| 음성 | OpenAI `input_audio_buffer.speech_stopped` 수신 / ElevenLabs VAD 점수가 발화(≥0.6)에서 침묵(≤0.35)으로 전환된 시점 | OpenAI `output_audio_buffer.started` 수신 / ElevenLabs `onModeChange`의 `speaking` 전환 |
| 텍스트 | 브라우저에서 텍스트 전송 직전 | 엔진별 첫 음성 신호. Sohri는 `sohri.tts_stream_start` |
| 전사 · 참고 | Sohri 사용자 전사 수신 / ElevenLabs 발화 종료 신호가 없을 때 사용자 전사 수신 | Sohri `sohri.tts_stream_start` / ElevenLabs 첫 `speaking` 전환 |

전사 메시지만 도착해서는 음성 응답이 완료된 것으로 기록하지 않습니다. OpenAI WebRTC는 오디오 델타가 아닌 [오디오 버퍼 시작 이벤트](https://developers.openai.com/api/reference/resources/realtime/server-events)를 사용합니다. ElevenLabs는 현재 사용 중인 [JavaScript SDK](https://elevenlabs.io/docs/eleven-agents/libraries/java-script)의 음성 모드와 VAD 콜백을 사용합니다. 발화 종료 기준을 확인할 수 없는 값은 음성 통계에 섞지 않습니다.

첫 인사는 표본으로 만들지 않습니다. 응답 전에 발화를 재개하거나, 연결을 종료하거나, 응답 오류·45초 초과가 발생한 턴은 사유를 기록하고 통계에서 제외합니다. 음성이 시작된 뒤 전사만 도착하여 시작 시점을 복원할 수 없으면 `시작 기준 없음`으로 제외합니다. 같은 입력/응답 이벤트는 중복 집계하지 않으며, 종료한 세션의 늦은 이벤트도 새 세션에 반영하지 않습니다. 음성이 이미 시작된 뒤의 끼어들기는 확정된 첫 응답 시간을 유지합니다.

모델명·입력 기준·시간·결과만 브라우저 `localStorage`에 최근 600개까지 저장합니다. 대화 내용과 API 키는 측정 기록에 저장하지 않습니다. 새로고침과 엔진 전환 후에도 기록이 유지되며, 저장을 사용할 수 없는 브라우저에서는 현재 화면에서 측정하고 JSON으로 내보낼 수 있습니다. 통계 카드는 현재 설정된 모델만 집계하고 변경 전 모델의 기록은 내역과 내보내기에 보존합니다. P95는 nearest-rank 방식이며 표본이 적으면 최댓값과 같을 수 있습니다.

## 5. 공정하게 비교하는 방법

1. 세 모드에 같은 역할, 금지사항, 답변 길이 지침을 넣습니다.
2. 조용한 동일 공간과 같은 마이크에서 같은 질문 세트를 사용합니다.
3. 각 모드를 최소 10회 반복하고 평균뿐 아니라 느린 응답도 기록합니다.
4. 첫 응답 지연, 끼어들기, 한국어 고유명사 인식, 답변 정확도와 분당 비용을 함께 비교합니다.

측정값은 네트워크·음성 처리 경로를 포함한 **브라우저 관측 기준의 근사 지연**입니다. 실제 스피커 재생 시각이나 순수 LLM 연산 시간과 다르며, 공급자마다 발화 종료 및 음성 시작 이벤트의 전달 시점도 다릅니다. 동일 환경·동일 입력 기준의 상대 비교용으로 사용하세요. ElevenLabs Agent의 내부 LLM 변경은 현재 표시되는 Agent 설정 모델명만으로 구분할 수 없으므로 Agent 설정을 바꿨다면 기록을 내보낸 뒤 초기화해서 비교하세요.

## 연결 구조

```text
1) ElevenLabs
Browser ── WebRTC ──> ElevenLabs Agent (ASR + LLM + TTS)

2) OpenAI Realtime
Browser ── WebRTC ──> OpenAI gpt-realtime-2.1
              ▲
       FastAPI가 단기 client secret 발급

3) ElevenLabs + OpenAI
Browser ── WebRTC ──> ElevenLabs Agent (ASR + turn + TTS)
                              │ text/SSE
                              ▼
                    FastAPI /v1/responses
                              │
                              ▼
                        OpenAI GPT-5.4
```

## 공식 문서

- [OpenAI GPT-Realtime-2.1](https://developers.openai.com/api/docs/models/gpt-realtime-2.1)
- [OpenAI Realtime WebRTC](https://developers.openai.com/api/docs/guides/realtime-webrtc)
- [OpenAI Realtime client secrets](https://developers.openai.com/api/reference/resources/realtime/subresources/client_secrets/methods/create)
- [ElevenLabs JavaScript SDK](https://elevenlabs.io/docs/eleven-agents/libraries/java-script)
- [ElevenLabs Custom LLM](https://elevenlabs.io/docs/eleven-agents/customization/llm/custom-llm)

## 5. ClawOps Trial phone (070, no SIP)

Available through the **ClawOps Phone** mode in the browser lab, or as a standalone module that uses
**ClawOpsAgent + OpenAI Realtime** so you can receive (and optionally place)
real KR 070 calls during a ClawOps Trial. SIP trunks / LiveKit / ngrok are
**out of scope** for this path — the agent SDK keeps a websocket to ClawOps.

### Trial limits (as of ClawOps Trial docs)

| Item | Limit |
|---|---|
| Duration | 3 days |
| Card | Not required |
| Numbers | 1 |
| Concurrent calls | 1 |
| Outbound | ~10 minutes total |
| Inbound | Unlimited within the trial |

### Env vars

Documented in [`.env.example`](./.env.example):

```dotenv
CLAWOPS_API_KEY=
CLAWOPS_ACCOUNT_ID=
CLAWOPS_FROM_NUMBER=070xxxxxxxx
CLAWOPS_TEST_TO_NUMBER=010xxxxxxxx   # optional standalone CLI outbound target

# Reused from the OpenAI Realtime browser lab:
OPENAI_API_KEY=
OPENAI_REALTIME_INSTRUCTIONS=...
OPENAI_REALTIME_VOICE=cedar
OPENAI_REALTIME_LANGUAGE=ko
OPENAI_REALTIME_MODEL=gpt-realtime-2.1
OPENAI_REALTIME_TRANSCRIPTION_MODEL=gpt-transcribe
```

### Install (optional dependency)

```bash
.venv/bin/python -m pip install -r requirements-clawops.txt
# or: .venv/bin/python -m pip install ".[clawops]"
```

Install into the same virtual environment that runs Uvicorn, then restart the server.
With uv, use `uv sync --extra clawops` and `uv run --extra clawops uvicorn app.main:app --reload`.
The [official SDK](https://pypi.org/project/clawops/) requires the `agent` and `openai` extras for this mode.
The base `requirements.txt` / FastAPI browser lab stays unchanged if you skip this.

If you see `ModuleNotFoundError: No module named 'clawops'`, the server's Python
environment is missing these dependencies. The phone start endpoint returns an
installation command using that Python executable; the browser lab keeps running.

### 웹에서 수신 / 발신 선택

1. **04 ClawOps Phone**을 선택합니다. 기본값은 **02 최적화 · 짧은 무음 감지**입니다. 비교할 때는 통화를 종료한 후 **04 기존 · 의미 감지**를 선택합니다.
2. **수신 대기**에서는 **수신 대기 시작**을 누르고 화면의 070 번호로 전화합니다.
3. **발신 전화**에서는 받는 분의 번호를 입력하고 **전화 걸기**를 누릅니다. `010-1234-5678` 또는 `+82 10-1234-5678` 형식을 사용할 수 있습니다.
4. 화면에서 발신 중, 통화 중, 응답 없음, 통화 종료 상태를 확인합니다. **종료**는 벨이 울리는 중에도 발신을 취소합니다.

같은 070 번호의 착신이 05·06용 SIP로 설정되어 있다면 먼저 **발신 전화**에서 본인 휴대폰으로 시험하세요. 04는 전화번호의 착신 라우팅 설정을 변경하지 않습니다.

웹페이지를 새로고침하면 실행 중인 전화 세션을 다시 표시합니다. 한 번에 한 세션만 실행하며,
수신 대기를 종료한 뒤 발신 메뉴로 전환할 수 있습니다. 번호는 브라우저 저장소에 보관하지 않습니다.
`CLAWOPS_TEST_TO_NUMBER`는 CLI의 기본 발신 번호이며, 웹에서는 메뉴와 입력한 번호로 명시적으로 발신합니다.
수신과 발신 모두 `OPENAI_API_KEY`, `OPENAI_REALTIME_MODEL`, `OPENAI_REALTIME_INSTRUCTIONS`를 공유합니다.

전화 시작 API는 `POST /api/clawops/start`에 `{"mode":"outbound","toNumber":"01012345678","profile":"adaptive_server"}`를 받습니다.
수신과 발신 모두 `profile`의 기본값은 `adaptive_server`입니다. `legacy`로 이전 동작을 선택할 수 있습니다. CLI에서도 `--profile legacy`로 바꿀 수 있습니다.
요청 본문을 생략하거나 `{"mode":"inbound"}`를 보내면 수신 대기합니다.
`GET /api/clawops/status`로 현재 세션을 확인하고, `POST /api/clawops/stop`에
`{"sessionId":"시작 응답의 sessionId"}`를 보내 해당 세션을 종료합니다.

구현은 [ClawOps 시작하기의 아웃바운드 예제](https://platform.claw-ops.com/docs/getting-started)와
[Python SDK 통화 제어](https://platform.claw-ops.com/docs/sdk/python)를 따릅니다.
발신에는 `agent.call()`을, 벨이 울리는 중의 취소까지 처리하기 위해 종료에는 `calls.update(status="completed")`를 사용합니다.

### 04의 턴 감지와 전화 측정값

기본 설정은 02와 같은 무음 120 ms, 임계값 0.45, 앞쪽 여유 300 ms와 한국어 전사를 사용합니다. OpenAI의 자동 응답·자동 중단을 끄고, 전화 서버가 8 kHz PCMU 입력과 발화 이벤트를 함께 확인합니다. 02의 브라우저와 달리 WebSocket에서는 재생 중에도 서버 VAD를 유지합니다. 재생이 끝나지 않은 동안 짧은 맞장구는 무시하고 질문이나 요청은 받아들입니다. 명확하게 이어진 발화는 460 ms, 약한 발화는 620 ms 기준으로 중단합니다. 전화 재생 대기열을 비우고 생성 중이면 취소한 뒤, 들리지 않은 뒷부분을 대화 기록에서 자릅니다. [OpenAI WebSocket 대화 제어](https://developers.openai.com/api/docs/guides/realtime-conversations)

미완성 표현에서는 마지막 말소리부터 최대 2.6초 기다립니다. 기다리는 사이 입력이 다시 들어오면 발화 시작 이벤트가 도착할 시간을 한 번 더 줍니다(최대 700 ms). 끼어든 요청에는 마지막 말소리에서 480 ms 이상 여유를 둡니다. 단답, 전사 지연, 배경 소음과 전화망 지연에 따라 실제 동작이 달라집니다.

브라우저의 **최근 통화 측정값**과 `GET /api/clawops/status`의 `turnMetrics`에서 다음 값을 확인합니다. 통화마다 초기화하며 서버는 측정용 녹음이나 전사 내용을 저장하지 않습니다.

| 값 | 측정 기준 |
|---|---|
| `lastResponseMs` | 상대의 마지막 말소리 감지부터 OpenAI 첫 음성 데이터 수신까지의 추정 시간. 첫 인사 제외 |
| `lastStopMs` | 끼어들기 시작부터 전화 재생 대기열을 비우도록 요청한 시점까지의 추정 시간 |
| `ignored` | 재생 중 맞장구로 판단해 답변을 이어간 횟수 |
| `interrupted` | 실제 재생 또는 생성을 중단 요청한 횟수 |

첫 음성 데이터와 중단 요청에는 휴대폰까지의 전송과 재생 지연이 포함되지 않습니다. 02 브라우저에서 측정한 속도와 차이가 날 수 있습니다.

### 기존 설정과 진단 로그

`legacy` 발신은 `CLAWOPS_OUTBOUND_VAD_EAGERNESS=high`를 기본으로 사용합니다. SDK 기본값인
`low`보다 발화가 끝났는지 기다리는 최대 시간이 짧습니다. 상대가 생각하면서 길게 쉬는
대화에서 AI가 너무 빨리 끼어들면 `.env`에 `CLAWOPS_OUTBOUND_VAD_EAGERNESS=auto`를
설정하고 서버를 재시작하세요. `low`, `medium`, `high`, `auto`를 지원하며 수신은 기존
`low`를 유지합니다. 이는 말끝 감지 설정이며 음성 재생 속도나 모델 자체의 생성 시간을
보장하는 설정은 아닙니다. [OpenAI VAD 설명](https://developers.openai.com/api/docs/guides/realtime-vad)

벨이 울릴 때 OpenAI 연결과 첫 인사를 준비하는 prewarm은 유지합니다. 실제 OpenAI로
전화망을 제외한 경로를 측정했을 때, 미리 생성된 인사는 attach 즉시 전송됐습니다.
앱의 `PhoneOpenAIRealtime`은 끼어들기로 취소한 이전 응답의 늦은 오디오를 버리고,
새 응답이 이전 재생 상태를 물려받지 않게 합니다. 종료 시 WebSocket 중복 close와
HTTP 클라이언트 누수도 방지합니다. SDK 내부 훅을 사용하므로 ClawOps 버전 범위를
`>=0.56,<0.57`로 제한하고 실제 SDK를 사용하는 회귀 테스트를 둡니다.

Uvicorn 로그의 `[PHONE-RT]`에는 다음 수치만 기록하며 음성·대화 내용은 저장하지 않습니다.

| 항목 | 의미 |
|---|---|
| `openai_ready.elapsedMs` | OpenAI 연결과 세션 설정에 걸린 시간 |
| `first_audio.speechStopToAudioMs` | 말끝 감지 이벤트 수신부터 첫 응답 오디오 수신까지의 시간; 첫 인사는 null |
| `response_done.maxDeltaGapMs` | 해당 응답의 OpenAI 오디오 도착 간격 최댓값 |
| `response_done.maxInputGapMs` | 통화 전체에서 ClawOps 입력 오디오 도착 간격 최댓값 |
| `response_done.maxInputSendMs` | 입력 오디오를 OpenAI에 보내는 데 걸린 시간 최댓값 |
| `interruptions` / `droppedAudioChunks` | 생성·재생 중 끼어들기로 추정한 횟수 / 취소 후 늦게 도착해 버린 오디오 이벤트 수 |

이 수치는 서버에서 관측한 값입니다. `speechStopToAudioMs`에는 말끝을 감지하기 전의
대기와 전화기까지의 재생 지연이 포함되지 않습니다. 오디오가 미리 버퍼링될 수 있으므로
`maxDeltaGapMs`만으로 실제 끊김을 판정해서는 안 됩니다. 수신·발신 통화에서 같은 문장을
말하며 비교하면 모델 응답 지연, 입력 네트워크 지연, 잦은 끼어들기를 구분하는 데 도움이 됩니다.

자동 검증: `python -m pytest -q` 및 `node --test tests/*.test.mjs`.
회귀 테스트는 전화망에 접속하거나 실제 전화번호로 발신하지 않습니다.

### CLI inbound (call your Trial 070)

```bash
python -m app.clawops_phone
# equivalent: python scripts/clawops_trial_phone.py
```

Leave the process running, then dial `CLAWOPS_FROM_NUMBER` from a mobile phone.
No public URL or SIP registration is required.

### CLI outbound test

```bash
python -m app.clawops_phone --to 01012345678
# or set CLAWOPS_TEST_TO_NUMBER and:
python -m app.clawops_phone --outbound-only
```

Outbound burns the Trial’s short outbound budget — prefer inbound for most demos.

### Scope notes

- Does **not** modify or break the FastAPI browser lab (`uvicorn app.main:app`).
- Does **not** set up ClawOps SIP endpoints, LiveKit, or BYOC trunks.


## 6. LiveKit Phone (mode 05, ClawOps SIP)

gpt-realtime-2.1 LiveKit 워커를 유지한 채, 전화만 ClawOps SIP 트렁크로 붙입니다.

- 설정 체크리스트: [docs/02-LIVEKIT_CLAWOPS_SETUP.md](./docs/02-LIVEKIT_CLAWOPS_SETUP.md)
- Mode 05 가이드: [docs/03-MODE05_CLAWOPS_LIVEKIT_GUIDE.md](./docs/03-MODE05_CLAWOPS_LIVEKIT_GUIDE.md)
- 아키텍처 세션 노트: [docs/04-livekit-clawops-session.md](./docs/04-livekit-clawops-session.md)
- ElevenLabs + GPT-5.4 가이드: [docs/01-ELEVENLABS_GPT54_AGENT_GUIDE.md](./docs/01-ELEVENLABS_GPT54_AGENT_GUIDE.md)
- 문서 목차: [docs/README.md](./docs/README.md)
- 설치: `pip install -r requirements-livekit.txt`
- API: `GET /api/livekit-phone/health`, `POST /api/livekit-phone/token`, `POST /api/livekit-phone/outbound`

모드 04(ClawOpsAgent)와 달리 상담 엔진은 LiveKit 워커입니다. 동일 070에서는 라우팅을 SIP로 바꿔야 합니다.

## 7. GPT-Live Phone (mode 06)

모드 05와 같은 SIP 트렁크·발신 순서입니다. 방에 부르는 워커 이름만 `LIVEKIT_GPT_LIVE_AGENT_NAME`입니다. GPT-Live 세션은 이 앱이 열지 않습니다. 워커 구현 지시는 [docs/06-TestAgent-GPT-Live-지시서.md](./docs/06-TestAgent-GPT-Live-지시서.md)에 있습니다.

- API: `GET /api/gpt-live-phone/health`, `POST /api/gpt-live-phone/token`, `POST /api/gpt-live-phone/outbound`
- 발신: GPT-Live 워커를 dispatch한 뒤 `CreateSIPParticipant`. metadata는 `{}`라서 워커가 다시 걸지 않고 SIP 참가자를 기다립니다.
- 착신: `POST /api/gpt-live-phone/inbound`가 공유 Dispatch rule의 워커 이름을 GPT-Live로 바꿉니다. 모드 05 착신은 그 규칙을 Realtime 워커로 되돌립니다. 070 번호의 착신 워커는 마지막으로 누른 착신 버튼을 따릅니다.

## 8. 어르신 녹음으로 발화 순서 비교하기

[사례별 보고서](output/voice-benchmark/comparison.html)와 [측정값 CSV](output/voice-benchmark/measurements.csv)는 로컬에서 열 수 있습니다. 보고서의 판정은 발화 순서와 시간을 다룹니다. 답변 내용의 정확도는 사례별 메모를 참고하세요.

1. 두 채널이 분리된 녹음은 `python scripts/call_timing.py input.ogg --human-channel 0`으로 로컬에서 발화 구간을 찾습니다. 채널 번호는 녹음에 맞추세요. 선택 의존성은 ffmpeg, ffprobe, numpy, onnxruntime과 `pip install --no-deps silero-vad==6.3`입니다.
2. 재생 시험은 실제 업체 API를 호출합니다. 동의 범위에 맞게 이름, 연락처, 건강 이야기가 없는 짧은 음성만 확인해 모노 WAV로 저장하세요. 전사가 포함된 측정 원본과 음성 파일은 저장소 밖의 비공개 디렉터리에 둡니다.
3. 아래 예시처럼 WAV 옆에 `plan.json`을 작성합니다. `leadMs`, `tailMs`는 잘라낸 파일 앞뒤에 남긴 여백입니다. 중간 쉼을 시험할 때는 `kind`를 `pause`로 설정합니다. 맞장구는 `backchannel`, 끼어들기는 `interrupt`를 사용하고 두 경우 모두 `prompt`와 `overlapMs`로 AI 답변 중 재생 시점을 지정합니다.

```json
{
  "url": "http://127.0.0.1:8009",
  "freshSession": true,
  "trials": [
    {"id":"N1", "wav":"N1.wav", "kind":"normal", "leadMs":100, "tailMs":120},
    {"id":"I1", "wav":"I1.wav", "kind":"interrupt", "leadMs":100, "tailMs":120,
     "prompt":"동네 산책길에서 볼 수 있는 것 세 가지를 한 문장씩 천천히 이야기해 주세요.", "overlapMs":650}
  ]
}
```

로컬 Voice Lab 서버, Chrome, Node.js의 `playwright` 패키지가 필요합니다. 설정된 모드만 명령 끝에 나열합니다. 같은 결과 디렉터리의 완료된 사례는 건너뛰므로 재시험 시 새 경로를 사용하세요.

```bash
node scripts/turn_benchmark.cjs ~/private/plan.json ~/private/run1 elevenlabs openai_realtime hybrid sohri
python scripts/score_turns.py ~/private/run1 > ~/private/provisional.json
```

자동 판정은 초안입니다. 실제 음성 겹침, 뒷말 누락, 맞장구 뒤 추가 답변을 전사와 이벤트에서 확인하세요. 기존 보고서는 검토가 끝난 자료로 다시 만들 수 있습니다.

```bash
python scripts/render_turn_report.py output/voice-benchmark/comparison.json output/voice-benchmark/comparison.html
```

### AA 실서버 통화 관찰값 갱신

같은 원본 통화를 다시 분석할 때는 위의 `call_timing.py` 결과를 첨부 순서에 맞춰 비공개 폴더에 `A.json`, `B.json`, `C.json`으로 저장합니다. 다음 명령은 보고서의 원본 위치와 발화 경계를 대조한 뒤 AA 관찰값을 갱신합니다. 재생 시험에서만 만든 쉼과 겹침은 원본 관찰 건수에서 제외합니다.

```bash
python scripts/recorded_turns.py output/voice-benchmark ~/private/timings
python scripts/render_turn_report.py output/voice-benchmark/comparison.json output/voice-benchmark/comparison.html
```

[전체 통화 관찰값 CSV](output/voice-benchmark/aa-observations.csv)의 행은 녹음에서 찾은 구간입니다. 같은 구간이 사례별 측정표에도 있을 수 있습니다. 음성 종료만으로 서버의 취소 이벤트나 발화 인식 여부를 확정하지 않습니다.
