# JevRA AI

프로필 정규화(파싱 → 전처리 → 표준 ID 판정)와 챗봇(질문 해석 → 도구 실행 → 답변)을 맡는 AI API 서버 저장소입니다.
- 정규화 판정과 챗봇 항목별 평가는 Jev(TypeSafe AI)와 규칙이 합니다.
- 챗봇 질문 해석·표준 ID 고르기·되묻는 문장은 LLM이 씁니다.

## 실행 환경

- Python 3.12 기준
- FastAPI, Uvicorn
- Docker

## 로컬 환경 준비

저장소 최상위 폴더에서 실행합니다.
스크립트는 `python -m src.preprocess.run`, `python -m eval.recommend`처럼 패키지 모듈로 실행합니다. import 전환과 변경 전후 검증 내용은 [docs/package_imports.md](docs/package_imports.md)에 있습니다.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

## 프로필 전처리 실행

```bash
python -m src.preprocess.run data/generated/*.md --out out     # MD 업로드
python -m src.preprocess.run 폼입력.json --out out              # 직접 입력(폼): 파싱 후 JSON 모양, 파싱 건너뜀
```

```text
프로필.md → out/parsed/<파일ID>.json        1차: 파싱 (원문 그대로 표 행으로 나눔)
         → out/preprocessed/<파일ID>.json  2차: 전처리 (정리값·비교용 키·mention)
```

## 정규화 실행 (전체 흐름)

프로필 하나를 넣으면 파싱부터 정규화 결과까지 한 번에 실행합니다 (LangGraph, `src/pipeline.py`).

```bash
python -m src.pipeline data/generated/V072.md --out out   # MD 업로드 (Jev 호출, .env 필요)
python -m src.pipeline 폼입력.json --out out               # 직접 입력(폼)
```

```text
parse → preprocess → judge ─(확신도 0.5~자동 기준 있음)→ retry → output
                           └─(없음)──────────────────────↗
out/parsed/<파일ID>.json · out/preprocessed/<파일ID>.json · out/normalized/<파일ID>.json
```

- judge: 별칭 → 호출 전 규칙 → 후보 → Jev 판정 / retry: 상위 후보로 좁혀 재질의 / output: 자동 반영·EXCLUDED·HR 분기
- 결과 형식과 분기 기준은 [docs/normalize_output.md](docs/normalize_output.md)에 있습니다.
- 판정 결과는 별칭(`out/alias/aliases.jsonl`)에 쌓여 같은 표기는 다음부터 Jev를 부르지 않습니다.

## 정규화 평가

```bash
python -m eval.candidates               # 호출 전 규칙 정확도·후보 적중률 (정답지 대조)
python -m eval.judge --target 100       # Jev 판정 소량 시험 (API 호출, .env의 TYPESAFE_API_KEY 필요)
python -m eval.judge --all --model jev  # 개발용 전체 평가: 기준값별 자동화율·자동 정밀도·위험 오류 (약 $1.2)
python -m eval.judge --report out/judge/all.jsonl   # 저장된 결과로 다시 집계 (호출 X)
python -m eval.pipeline                 # 통과 테스트: 개발용 전체 흐름 → 흐름 오류·자동 처리 정밀도·HR 사유 (별칭 끔)
python -m eval.calibration              # 유형별 확신도 보정: 정규화 결과(data/template) × 정답지 → 구간별 정답률·기준값별 자동화율 (호출 X)
python -m unittest discover tests       # 단위 테스트 (네트워크 없이)
python -m eval.judge --target 100 --model openai_decision   # 대체 모델만으로 시험 (OPENAI_API_KEY 필요)
python -m eval.compare_models jev gpt …   # 같은 표본을 모델마다 돌린 judge.py 결과 → 정확도·비용·시간 비교표 (호출 X, experiments/ 참고)
```

- `data/test/`(시험용 100명·정답지, BE 템플릿 형식)는 최종 평가용입니다. 개발 중에는 돌리지 않습니다 (사용 이력: 2026-12-09 확신도 기준값 검증 1회).
- 가상 프로필 생성기는 `generator/`에 있습니다 (#170에서 다시 추가). 생성 기준은 `generator/생성기준.md`, 생성 뒤 `python -m generator.check data/generated data/gold/gold_normalize.jsonl`(템플릿 형식도 됨: `data/template/profiles`·`data/test/profiles`)로 연차 분포·상관계수·정합성·등급 규칙(직무등급·스킬셋 수준·숙련도)·다양성을 검사합니다 (결과 `out/check/`).
- BE 적재용 개발용 500명은 `data/template/`에 있습니다: 클라이언트 경력 템플릿 형식 원본 `profiles/V*.md` → `parsed/` → `preprocessed/` → `normalized/` (단계별 JSON, 파일 ID 같음), 정답지 `gold_normalize.jsonl`. `python -m generator.to_template data/generated <폴더> data/gold/gold_normalize.jsonl`로 템플릿 MD·정답지를 만들고 `src/pipeline.py`로 단계별 JSON을 만듭니다.
- 응답은 `out/cache/judge/`에 저장되어, 같은 질문의 유효한 캐시는 다시 호출하지 않습니다. 질문별 답변·후보·확률 형식을 검증하고, 손상되거나 형식이 맞지 않는 캐시는 다시 호출해 교체합니다.
- Jev 호출 또는 응답 형식 검증이 실패하면 `config/models.yml`의 `fallback`(OpenAI Decisions)으로 교체 호출하고, 그래도 실패하면 HR 검토로 넘깁니다.
- 판정 순서: HR 별칭 → 호출 전 규칙 → 모델 별칭 → Jev. 별칭은 `out/alias/aliases.jsonl`에 쌓입니다 (모델 판정은 그 모델의 자동 확정 기준값 `thresholds.auto` 이상만). `eval/judge.py`는 외운 답을 막으려고 기본으로 별칭을 끄며, `--alias`로 켭니다.
- Gemini 무료 등급 키는 보낸 내용이 Google 학습에 쓰이므로 가상 프로필에만 씁니다. 실제 구성원 프로필은 유료 등급 키로만 보냅니다.

## 챗봇 흐름

`POST /api/v1/chat`은 에이전트(`src/chatbot/agent.py`, LangGraph)가 처리합니다 (플로우차트 v7).

```text
interpret ─(되묻기·안내)→ 끝
    └→ plan → execute → verify ─(정상·다시 해도 같은 문제)→ answer
                 ↑          │
                 └─ repair ←┘ (통신 실패만, 최대 2회)
```

- interpret: 질문 해석 (`query.py`). 목적·조건 → 표준 ID 연결, 못 찾으면 되묻기
- plan: 목적 → 분기 ①~④ → 도구 실행 순서 (처음에 한 번)
- verify: 도구 결과를 코드로 검사. 검색 0명은 정상 결과 (조건을 풀어 다시 검색하지 않음)
- repair: 오류 원인(`kind`)별로 처리. 통신 실패(`network`)만 그 단계를 다시 실행하고, 입력 오류·미지원 조건(`request`·`invalid_args`)·데이터 없음(`missing`)·코드 버그(`bug`)는 다시 하지 않고 바로 안내 (`INVALID_INPUT`·`NOT_FOUND`·`TEMPORARY_ERROR` + 완료된 단계 결과). 사용자가 골라야 하면(`ask`) 되묻기
- Jev 일부 실패는 평가 도구 안에서 실패한 사람만 한 번 더 묻고, 그래도 실패하면 그 사람 점수를 None으로 두고 계속

| 분기 | 도구 순서 |
|---|---|
| ① 사람 찾기 · ② 비슷한 경험 | search_people → evaluate_candidates → get_career_evidence |
| ③ 점검·분포 | search_people → aggregate_capabilities |
| ④ 성장 확인 | search_people → compare_people |

<!-- TOOLS_TABLE:START -->
| 도구 | 파일 | 입력 (`*` 필수) | 필수 결과 | 재실행 | 설명 |
|---|---|---|---|---|---|
| 사람 찾기 `search_people` | `src/chatbot/search.py` | `filters`, `target`, `askedAt` | `candidates` | O | 질문 조건으로 사람별 상세를 거름, 0명도 정상. 데이터는 `backend.search()` |
| 항목별 평가 `evaluate_candidates` | `src/chatbot/evaluate.py` | `query`*, `askedAt` | `ranked` | O | 조건별 축 값(등급 → 관련 → 전체 프로젝트 수, 룰베이스) → 축 2개 → 추천 최대 10명 |
| 경력 근거 `get_career_evidence` | `src/chatbot/evidence.py` | `expand` | `evidence` | O | 추천 인원의 원문 경력 MD 전체 + 그래프에 있는 펼칠 것 노드 (그래프에 없는 경력은 원문 MD로, `backend.profile_md()`) |
| 분포 집계 `aggregate_capabilities` | `src/chatbot/aggregate.py` | `dimensions`*, `askedAt` | `bars` | X | 검색된 사람의 기술·역할·도메인·고객사·프로젝트·직무별 인원 (화면은 트리맵) |
| 비교 `compare_people` | `src/chatbot/compare.py` | `focus` | `table` | O | 한 명 vs 비교 집단 평균 (비교표·평균 대비 산점도) |
| 되묻기 `ask_user` | `src/chatbot/agent.py` | `about`*, `question`*, `options`* | `ask` | X | 사용자에게 선택지(보기)를 제시해 되묻기 요청 (이어서 실행은 #137) |
<!-- TOOLS_TABLE:END -->

- 도구는 `run(args, prev)`로 만들고 `agent.py`의 `TOOLS` 명세 등록부에 등록합니다. 도구 표는 `python -m src.chatbot.agent --sync-readme`로 자동 생성하며, 결과 모양은 `agent.py` 맨 위 "결과 모양", 예시는 `tests/test_agent.py`의 `EXAMPLE`
- 도구 단독 실행: `python -m src.chatbot.agent <도구이름> --args args.json --prev prev.json` (목록은 `--list`)
- 찾는 범위(내 팀·전사)는 서버가 로그인 권한으로 정합니다

## 챗봇 평가

```bash
python -m eval.compare                  # 질의 해석: 개발용·개발용2·검증용 요약 (검증용은 합계만)
python -m eval.questions --set dev2     # 질의 해석 한 세트 자세히
python -m eval.recommend                # 룰베이스 추천 검증: 적재 데이터(data/template)로 정해 둔 질문 → 순위·축 검사 (LLM·Jev 없음, out/eval/recommend.json)
python -m eval.recommend_rules          # 추천 수치 독립 대조·민감도·경력순/관련 행 수순 비교 (개발용만, LLM·Jev 없음)
```

- 질문 세트(`data/questions/`)와 기준은 [docs/question_set.md](docs/question_set.md). 고칠 때는 개발용·개발용2만 보고, 검증용은 합계만 봅니다. 시험용은 쓰지 않습니다.
- 추천(#171)은 Jev 확신도 대신 룰베이스입니다: 조건마다 축 값 = (등급 하·중·상 + 같은 등급 안 관련 프로젝트 수 위치, 같으면 전체 프로젝트 수) / 3, 후보 간 차이가 큰 조건 2개가 산점도 축, 추천도 = 1 − (1,1)까지 거리/√2. 조건이 1개면 x 축 = 경력. 등급 규칙은 데이터 생성과 같은 `src/grade.py`입니다.

## API 서버 실행

```bash
set -a && . ./.env && set +a            # Jev 키 등 (값은 .env.example 참고)
python -m uvicorn main:app --host 0.0.0.0 --port 8000
curl http://localhost:8000/health       # {"status":"ok"}
```

| 주소 | 하는 일 | 형식 |
|---|---|---|
| `GET /health` | 배포 검사용 (응답 고정, 모델·DB 상태는 보지 않음) | - |
| `GET /api/v1/health` | 서버 상태 + 판정 모델 버전 + 표준 목록 버전 | - |
| `POST /api/v1/standards/refresh` | BE에서 표준 목록·별칭을 다시 가져옴 (`BE_STANDARDS_URL`) | `src/standards.py` |
| `POST /api/v1/normalize` | 프로필 1건 정규화 (MD 원문 또는 폼) | [docs/normalize_output.md](docs/normalize_output.md) |
| `POST /api/v1/normalize/hr-decisions` | HR 확정 결과 → 별칭 저장, BE `entity_alias` 행 반환 | [docs/normalize_output.md](docs/normalize_output.md) |
| `POST /api/v1/chat` | 질문 → 에이전트: 해석 → 도구 실행 계획 → 실행 → 검증·보정 → 답변. 되묻기(clarify)·안내(notice)는 해석 단계에서 | `src/chatbot/agent.py`, 해석은 [docs/chatbot_query.md](docs/chatbot_query.md) |

필드 이름은 camelCase입니다. 배포(이미지 빌드·자동 배포)는 [docs/deployment.md](docs/deployment.md)에 있습니다.

## Docker 실행

```bash
docker build -t jevra-ai:local .
docker run -d --name jevra-ai-local -p 8001:8000 jevra-ai:local
curl http://localhost:8001/health   # {"status":"ok"}
```

- 컴퓨터에서 접속하는 포트: 8001 / 컨테이너 내부 서버 포트: 8000
- 로그: `docker logs jevra-ai-local`
- 중지·재시작: `docker stop jevra-ai-local` / `docker start jevra-ai-local`

이미지에는 `main.py`, `src/`, `config/`가 들어갑니다. 키는 `docker run --env-file .env`로 넘깁니다.

## 폴더 구조

```text
JevRA-AI/
├─ .github/                   # PR·이슈 템플릿, Jira 연동 워크플로
├─ README.md
├─ requirements.txt           # Python 의존성
├─ .env.example               # API 키 이름만 (값은 비움)
├─ .gitignore
├─ main.py                    # FastAPI 서버 (정규화·HR 확정·표준 갱신·챗봇 API)
├─ Dockerfile                 # API 서버 이미지 빌드·실행 설정
├─ .dockerignore              # Docker 빌드 제외 파일
├─ k8s/ai.yaml                # 쿠버네티스 배포 설정
├─ docs/
│  ├─ normalization_policy.md # 정규화 기준
│  ├─ preprocess_output.md    # 전처리 결과 형식
│  ├─ normalize_output.md     # 정규화 결과 형식 (BE 공유용)
│  ├─ chatbot_query.md        # 챗봇 질의 해석 명세 (BE 공유용)
│  ├─ question_set.md         # 챗봇 질문 세트 만드는 법
│  └─ deployment.md           # 이미지 빌드·자동 배포
├─ config/                    # 시스템이 읽는 것
│  ├─ standard.yml            # 표준 목록
│  ├─ entity_types.yml        # Jev 판정 설정: 무엇을 물을지 (유형별 후보·문맥·기준)
│  └─ models.yml              # 판정 모델 설정: 누구에게 물을지 (모델 버전·확신도 기준값)
├─ src/                       # 시스템 코드
│  ├─ pipeline.py             # 전체 흐름 (LangGraph): 파싱 → 전처리 → 판정 → 재질의 → 출력
│  ├─ standards.py            # 표준 목록·별칭을 BE에서 가져와 바꿈
│  ├─ grade.py                # 등급 규칙: 경력 + 관련 프로젝트 수 → 직무등급·스킬셋 수준·숙련도 (생성기·추천 공용)
│  ├─ preprocess/
│  │  ├─ parser.py            # P1 파싱: 프로필 Markdown → 표 행
│  │  ├─ preprocess.py        # P2·P3 전처리: 정리값·비교용 키·mention
│  │  └─ run.py               # 실행 진입점
│  ├─ normalize/
│  │  ├─ candidates.py        # Jev 호출 전 규칙·후보 찾기
│  │  ├─ judge.py             # Jev 판정 호출 (행 단위 요청, 기술은 종류 → 기술 2단계)
│  │  ├─ alias.py             # 별칭: 이전 판정 재사용 (HR 판정 우선, BE entity_alias 반영)
│  │  └─ decide.py            # 판정 후 분기 (자동 반영·재질의·HR) + 결과 형식
│  └─ chatbot/
│     ├─ agent.py             # 챗봇 에이전트 (LangGraph): 해석 → 계획 → 도구 실행 → 검증·보정 → 답변
│     ├─ backend.py           # 백엔드 호출 모듈: 표준 목록·검색·경력서·역량·보유자 (가짜 데이터·오류 분류)
│     ├─ query.py             # 질문 해석: query / clarify / notice (LLM①·규칙·LLM②)
│     ├─ evaluate.py          # 항목별 평가 도구: 조건별 축 값(등급 → 관련 → 전체 프로젝트 수, 룰베이스) → 축 선택 → 추천 순위
│     ├─ score.py             # 평가 조건 뽑기·후보 근거 문장 (evaluate.py가 씀), 옛 choice 평가
│     └─ llm.py               # 챗봇 LLM 호출
├─ eval/                      # 정답지 대조 평가 (시스템은 안 읽음)
│  ├─ candidates.py           # 규칙 정확도·후보 적중률
│  ├─ judge.py                # Jev 판정 평가 (기준값별 자동화율·위험 오류)
│  ├─ pipeline.py             # 통과 테스트 (전체 흐름 + 정답지 대조)
│  ├─ questions.py            # 챗봇 질의 해석 평가 (세트 하나)
│  ├─ compare.py              # 챗봇 질의 해석 세트별 요약
│  └─ recommend.py            # 룰베이스 추천 검증 (정해 둔 질문 → 순위·축)
├─ tests/                     # 단위 테스트 (네트워크 없이: Jev·LLM은 가짜)
└─ data/
   ├─ generated/              # 가상 프로필 V001.md ~ V500.md
   ├─ gold/                   # 정답지 gold_normalize.jsonl
   ├─ questions/              # 챗봇 질문 세트 (개발용·개발용2·검증용·시험용)
   └─ test/                   # 정규화 시험용 프로필·정답지 (최종 평가 1회용)
```

## 주의 사항

- API 키는 `.env`에서 관리하고 저장소에 올리지 않습니다. 변수 이름은 `.env.example`에 작성합니다.
- `/health`만 확인할 때는 환경 변수가 없어도 됩니다. 정규화·챗봇은 `TYPESAFE_API_KEY`, 표준 갱신은 `BE_STANDARDS_URL`(필요하면 `BE_STANDARDS_TOKEN`), 챗봇 LLM은 `CHATBOT_LLM_*`(키·주소, 되묻는 문장 모델. 없으면 정해 둔 문구), `CHATBOT_PARSE_MODEL`(질문 해석, 기본 gpt-4.1), `CHATBOT_PICK_MODEL`(표준 ID 고르기, 기본 gpt-4o)을 씁니다. 같은 키·주소를 쓰고, 해석이 실패하면 잠시 후 다시 안내합니다.
- `.venv/`와 `__pycache__/`는 저장소에 올리지 않습니다.
- 샘플 프로필(P01~P10)은 저장소에 올리지 않습니다.
- 정답지(`data/gold/`)와 질문 세트(`data/questions/`)는 평가에만 사용합니다. 프롬프트에 평가 문장을 넣지 않습니다.
