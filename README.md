<div align="center">

<img width="160" alt="JevRA 로고" src="docs/media/logo.png" />

# JevRA AI

`제각각인 경력 표기를 표준으로 잇고, 자연어 질문을 인재 탐색으로 바꾸다`

[![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-API-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![LangGraph](https://img.shields.io/badge/LangGraph-1.2-1C3C3C?logo=langchain&logoColor=white)](https://www.langchain.com/langgraph)
[![Docker](https://img.shields.io/badge/Docker-Image-2496ED?logo=docker&logoColor=white)](https://www.docker.com/)

[⚙️ 백엔드](https://github.com/4vanna/JevRA-Server) · [📂 프론트엔드](https://github.com/4vanna/JevRA-Client) · [☸️ 인프라 · Cypher 시드](https://github.com/4vanna/JevRA-Infra-Public) · [🧪 실험 기록](experiments/README.md) · [📘 정규화 기준](docs/normalization_policy.md) · [💬 챗봇 질의 명세](docs/chatbot_query.md)

</div>

<br />

## 프로젝트 소개

경력기술서의 표기를 **표준 ID로 정규화**하고, 자연어 질문을 **조건으로 해석해 인재를 찾는** AI API 서버입니다.

| 문제 | 해결 |
| --- | --- |
| 같은 기술·고객사도 사람마다 다르게 적음 (`자바 · JAVA · Java8`) | 규칙·별칭으로 먼저 확정, 남은 것만 **Jev(TypeSafe AI)** 판정 |
| LLM은 틀린 답도 높은 확신으로 답함 | 유형별 **확신도 기준값** 이상만 자동 확정, 나머지는 **HR 검토** |
| HR이 같은 표기를 반복 검토 | HR 확정 결과를 **별칭**으로 저장해 다음부터 자동 처리 |
| 자연어 질문을 검색 조건으로 바꾸기 어려움 | LLM은 **해석만**, 후보 순위는 **규칙**으로 계산 |

| 저장소 | 담당 |
| --- | --- |
| **JevRA AI (이 저장소)** | 정규화 · 챗봇 (FastAPI + LangGraph), 외부 노출 없음 (ClusterIP) |
| [백엔드](https://github.com/4vanna/JevRA-Server) | 데이터 저장 · 그래프(Neo4j) 조회 · 권한 |
| [프론트엔드](https://github.com/4vanna/JevRA-Client) | Electron 앱 화면 |
| [인프라 · Cypher 시드](https://github.com/4vanna/JevRA-Infra-Public) | EKS 공용 리소스 · 풀스택 Compose · 단독 Neo4j Cypher 시드 |

<br />

## 최종 평가 결과

> 개발 중 보지 않은 **시험용 데이터로 1회** 측정 · [최종 실행 기록](experiments/2026-12-11_final-test.md)

| 구분 | 지표 | 결과 | 기준 |
| --- | --- | ---: | --- |
| 정규화 | 자동 처리 | **95.0%** | 시험용 100명 · 11,832건 |
| | 자동 처리 정밀도 | **99.98%** | 개발+시험 73,240건 중 오류 17건 (시험용 0건) |
| | HR 검토 1순위 제안 정답 | **95.9%** | HR 검토 595건 |
| | LLM 전면 사용 대비 | 위험 오류 **252 → 2건** · 비용 **1/7** · 시간 **1/11** | 개발용 같은 표본 4,108건 |
| 챗봇 | 검색 조건·표준 ID 해석 | **93.7%** | 검색 질문 118 / 126개 |
| | 실행 경로 (도구 순서) | **98.0%** | 질문 147 / 150개 |
| | 되묻기 precision · recall | **91.7% · 91.7%** | 되묻기 12개 |
| 업무 효과 | HR 검토 절감 | **약 187시간 / 100명** | 1건 60초 가정 (실측 아님) |

| 한계 | 수치 |
| --- | --- |
| 가상 데이터로만 평가 | 실제 경력기술서에서는 낮아질 수 있음 |
| 고객사·프로젝트명 HR 검토 비율 | 18% · 14% |
| 챗봇 '비슷한 경험' 목적 구분 | 해당 시나리오 완전 일치 47.8% |

<br />

## 핵심 기능

### 1. 경력 정규화 파이프라인

[`src/pipeline.py`](src/pipeline.py) (LangGraph) · 판정 유형 11개 (프로젝트·기술·고객사·역할·자격증 등)

```text
parse → preprocess → judge ─(확신도 0.5~자동 기준 사이)→ retry → output
                           └─(그 외)────────────────────────↗
```

| 단계 | 하는 일 |
| --- | --- |
| parse | 경력기술서 Markdown·폼 → 표 행 (원문 위치 기록) |
| preprocess | 정리값 · 비교용 키 · 행 문맥(프로젝트·기간·역할) |
| judge | **HR 별칭 → 호출 전 규칙 → 모델 별칭 → Jev** (앞에서 끝나면 Jev 호출 없음) |
| retry | 애매한 확신도 재질의 (기본 끔: 호출 13%에 자동 반영 13건뿐) → 끄면 HR 검토 + 1순위 제안 |
| output | 기준값(0.7, 고객사 0.8) 이상 자동 확정 · EXCLUDED · HR 검토 (NEW · LOW_CONFIDENCE · UNDECIDABLE) |

관련 구현: [판정](src/normalize/judge.py) · [규칙·후보](src/normalize/candidates.py) · [분기](src/normalize/decide.py) · [결과 형식](docs/normalize_output.md)

### 2. HR 확정 결과 → 별칭

| 항목 | 내용 |
| --- | --- |
| 입력 | `POST /api/v1/normalize/hr-decisions` (HR 확정 결과) |
| 출력 | 별칭 저장 + 백엔드 `entity_alias` 행 반환 |
| 효과 | 50명씩 10번 등록 시 HR 검토 **4.2% → 1.0%** ([정규화 실험 B](experiments/2026-12-10_normalize-ablation.md)) |

관련 구현: [별칭](src/normalize/alias.py) · [표준 목록 갱신](src/standards.py)

### 3. 대화형 질의 해석 · 되묻기

[`src/chatbot/agent.py`](src/chatbot/agent.py) (LangGraph) · `POST /api/v1/chat`

```text
interpret ─(되묻기·안내)→ 끝
    └→ plan → execute → verify ─(정상·다시 해도 같은 문제)→ answer
                 ↑          │
                 └─ repair ←┘ (통신 실패만, 최대 2회)
```

| 해석 | 내용 |
| --- | --- |
| 목적 | 사람 찾기 · 비슷한 경험 · 점검·분포 · 성장 확인 |
| 조건 | 기술 · 역할 · 도메인 · 고객사 · 기간 → 표준 ID |
| 모호할 때 | 보기를 주고 되묻기 (최대 2번) |
| 범위 밖 | 안내 (notice) |

| 분기 | 도구 순서 |
| --- | --- |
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

- 도구 표 갱신: `python -m src.chatbot.agent --sync-readme` · 단독 실행: `python -m src.chatbot.agent <도구이름> --args args.json --prev prev.json`
- 조회 범위(내 팀·전사): 백엔드가 로그인 권한으로 결정 · 사용자 토큰은 그 요청에만 쓰고 저장 안 함

관련 구현: [질문 해석](src/chatbot/query.py) · [백엔드 호출](src/chatbot/backend.py) · [해석 명세](docs/chatbot_query.md)

### 4. 규칙 기반 추천 순위

| 항목 | 내용 |
| --- | --- |
| 비교 순서 | 조건별 등급(하·중·상) → 관련 프로젝트 수 → 전체 프로젝트 수 |
| 산점도 축 | 후보 간 차이가 큰 조건 2개 |
| 재현성 | 동점까지 규칙으로 결정 → 같은 질문 = 같은 순위 |
| 검증 | 기준 구현과 20사례 **불일치 0** · 작은 변경에도 상위 10명 **98.3~100% 유지** ([추천 실험](experiments/2026-12-10_recommend-rules.md)) |

관련 구현: [항목별 평가](src/chatbot/evaluate.py) · [등급 규칙](src/grade.py) · [근거 문장](src/chatbot/score.py)

### 5. API

| 주소 | 하는 일 |
| --- | --- |
| `GET /health` | 배포 검사 (응답 고정) |
| `GET /api/v1/health` | 서버 상태 · 판정 모델 버전 · 표준 목록 버전 |
| `POST /api/v1/standards/refresh` | 백엔드에서 표준 목록·별칭 다시 가져옴 |
| `POST /api/v1/normalize` | 프로필 1건 정규화 (MD 원문 또는 폼) |
| `POST /api/v1/normalize/hr-decisions` | HR 확정 → 별칭 저장 · `entity_alias` 행 반환 |
| `POST /api/v1/chat` | 질문 → 해석 → 도구 실행 → 검증 → 답변 |

필드 이름: camelCase · 형식: [정규화 결과](docs/normalize_output.md) · [챗봇 질의](docs/chatbot_query.md)

<br />

## 기술적으로 신경 쓴 부분

<details>
<summary><b>[정확도 / 비용] LLM 앞에 규칙과 별칭</b></summary>
<br />

| | 내용 |
| --- | --- |
| 문제 | LLM 단독은 틀린 답도 높은 확신 → 사람이 못 보는 오답. 큰 목록에서 붕괴 (프로젝트 정확도 41.8%) |
| 해결 | 별칭·호출 전 규칙으로 먼저 확정 → 남은 것만 후보로 좁혀 Jev 판정 |
| 결과 | 정확도 88.2% → **97.6%** · 위험 오류 252 → **2건** · 비용 1/7 · 시간 1/11 |
| 단계 효과 | 규칙을 끄면 HR 5.3% → 11.4% · 위험 오류 13 → 30건 |

관련 기록: [정규화 실험 B](experiments/2026-12-10_normalize-ablation.md)

</details>

<details>
<summary><b>[신뢰도] 유형별 확신도 기준값 · HR 분기</b></summary>
<br />

| | 내용 |
| --- | --- |
| 문제 | 같은 기준이면 고객사 같은 헷갈리는 유형에서 오확정 증가 |
| 해결 | 정답지로 확신도 보정 (`eval/calibration.py`) → 기준값 0.7 · 고객사 0.8 (`config/models.yml`) |
| 실패 처리 | Jev 실패 → 대체 모델(OpenAI Decisions) → 그래도 실패하면 HR 검토 |
| 결과 | 정밀도 **99.98%** 유지 · HR 검토 **5%** · 1순위 제안 정답 **95.9%** |

관련 구현: [판정 모델 설정](config/models.yml) · [분기](src/normalize/decide.py)

</details>

<details>
<summary><b>[챗봇] LLM은 해석만, 순위·검사는 코드로</b></summary>
<br />

| | 내용 |
| --- | --- |
| 문제 | 순위까지 LLM이면 같은 질문에도 결과가 바뀌고 이유 설명이 어려움 |
| LLM 사용 | 질문 해석(gpt-4.1) · 표준 ID 고르기(gpt-4o, 규칙으로 못 찾은 것만) |
| 코드 처리 | 순위 계산 · 도구 결과 검사 · 오류 원인(`kind`)별 처리 (통신 실패만 재실행) |
| 결과 | 조건 해석 **93.7%** · 실행 경로 **98.0%** · 질문당 약 **1.5초 · $0.0076** (개발용, 백엔드 검색 제외) |

관련 기록: [챗봇 실험](experiments/2026-12-10_chatbot-stages.md)

</details>

<details>
<summary><b>[평가 설계] 가상 데이터 · 데이터 분리</b></summary>
<br />

| | 내용 |
| --- | --- |
| 문제 | 실제 경력은 정답지를 만들 수 없음 · 같은 데이터로 고치고 평가하면 성능이 부풀려짐 |
| 데이터 생성 | 표기 변형 규칙 86개 · 별칭 씨앗 584개 → 가상 프로필 + 정답지 (`generator/`) |
| 데이터 분리 | 개발용으로만 수정 · 검증용은 합계만 · 시험용은 마지막 1회 |
| 결과 | 자동 처리 개발 96.0% → 시험 95.0% · 챗봇 시험 82.0% (개발 83.9%, 검증 79.3% 사이) → 과적합 신호 없음 |

관련 기록: [생성 기준](generator/생성기준.md) · [질문 세트](docs/question_set.md) · [실험 기록](experiments/README.md)

</details>

<details>
<summary><b>[운영] 표준 목록 갱신 · 동시 요청</b></summary>
<br />

| | 내용 |
| --- | --- |
| 문제 | 표준 갱신 중 요청이 섞이면 서로 다른 목록으로 판정 |
| 해결 | 진행 중 요청이 끝난 뒤 단독 적용 · 검사 통과 후 교체 · 저장 실패 시 이전 파일 복원 |
| 보안 | 사용자 토큰 없는 챗봇 요청은 백엔드 호출 안 함 |
| 확인 | `/api/v1/health` · 정규화 응답의 `standardVersion` |

관련 문서: [배포·운영](docs/deployment.md)

</details>

<br />

## 기술 스택

| 구분 | 기술 |
| --- | --- |
| Core | Python 3.12 · FastAPI · Uvicorn · LangGraph |
| AI | Jev (TypeSafe AI) · OpenAI (gpt-4.1 · gpt-4o · gpt-4o-mini) · OpenAI Decisions (gpt-6-luna, 대체 판정) |
| Data | YAML 표준 목록·설정 · JSONL 별칭·정답지·질문 세트 |
| Quality | unittest (네트워크 없이) · 정답지 대조 평가 (`eval/`) |
| Infra / Collaboration | Docker · AWS ECR · EKS (Kubernetes) · GitHub Actions (빌드·health 검사·배포·Jira 연동) |

<br />

## 폴더 구조

```text
JevRA-AI/
├─ main.py                 # FastAPI 서버
├─ config/                 # 표준 목록 · Jev 판정 설정 · 모델 버전·기준값
├─ src/
│  ├─ pipeline.py          # 정규화 전체 흐름 (LangGraph)
│  ├─ standards.py         # 표준 목록·별칭 갱신
│  ├─ grade.py             # 등급 규칙 (생성기·추천 공용)
│  ├─ preprocess/          # 파싱 · 전처리
│  ├─ normalize/           # 규칙·후보 · Jev 판정 · 별칭 · 분기
│  └─ chatbot/             # 에이전트 · 질문 해석 · 도구 · 백엔드 호출
├─ eval/                   # 정답지 대조 평가
├─ experiments/            # 실험 기록
├─ generator/              # 가상 프로필·정답지 생성기
├─ data/                   # 프로필 · 정답지 · 질문 세트 (개발·검증·시험)
├─ tests/                  # 단위 테스트
├─ docs/                   # 명세 · 기준 · 배포
├─ k8s/ai.yaml             # 쿠버네티스 배포
├─ .github/                # 템플릿 · 워크플로
├─ Dockerfile
└─ requirements.txt
```

<br />

## Getting Started

### 외부 유료 AI API

| API | 용도 | 환경 변수 |
| --- | --- | --- |
| [Jev (TypeSafe AI)](https://typesafe.ai) | 프로필 정규화 판정(표준 ID 결정) · 챗봇 조건의 뜻 후보 찾기 | `TYPESAFE_API_KEY` |
| [OpenAI](https://platform.openai.com) | 챗봇 질문 해석(`gpt-4.1`) · 표준 ID 고르기(`gpt-4o`) · 되묻는 문장(`gpt-4o-mini`) | `CHATBOT_LLM_API_KEY` |
| [OpenAI Decisions](https://platform.openai.com) | Jev 호출 실패 시 대신 판정 (`gpt-6-luna`) | `OPENAI_API_KEY` |

### 실행

```bash
# 1. 프로젝트 폴더로 이동
cd JevRA-AI

# 2. 가상환경 · 패키지 설치 (Python 3.12 이상)
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# 3. 환경 변수 (아래 표의 값만 채움)
cp .env.example .env

# 4. 서버 실행 (BE_* 값은 환경 변수로만 읽으므로 .env를 먼저 올림)
set -a && . ./.env && set +a
python -m uvicorn main:app --host 0.0.0.0 --port 8000

# 5. 동작 확인 (API 문서: http://localhost:8000/docs)
curl http://localhost:8000/health   # {"status":"ok"}
```

### 환경 변수 (`.env`)

| 변수 | 구분 | 값 |
| --- | --- | --- |
| `TYPESAFE_API_KEY` | 필수 | Jev 키 |
| `CHATBOT_LLM_API_KEY` | 필수 | OpenAI 키 (챗봇) |
| `BE_BASE_URL` | 필수 (챗봇) | BE 주소, `/api/v1` 앞까지 · 로컬 `http://localhost:8080` · 배포 예시 `https://api.example.com` |
| `OPENAI_API_KEY` | 선택 | OpenAI 키 (없으면 Jev 실패 시 바로 HR 검토) |
| `BE_STANDARDS_URL` | 선택 | `http://localhost:8080/internal/api/v1/standards/export` (비우면 `config/standard.yml`) · 로컬 BE에서만 됨 (배포 Ingress는 `/internal` 미개방) |
| `BE_STANDARDS_TOKEN` | `BE_STANDARDS_URL` 사용 시 필수 | BE의 `BE_STANDARDS_TOKEN`과 같은 값 |

| 주의 | 내용 |
| --- | --- |
| 나머지 칸 | `GEMINI_*` · `GENERATOR_LLM_*` 등은 비워 둠 |
| 표준 토큰 | BE에 토큰이 없으면 내보내기가 503 → AI는 `config/standard.yml` 사용 (서버는 정상 실행) |
| 주석 | 값 뒤에 주석 금지 (`KEY=abc  # 설명` ✕, 주석까지 값으로 읽힘) → 윗줄에 작성 |

### 챗봇 호출

BE에 로그인해 받은 **사용자 토큰** 필요 (토큰이 없으면 BE를 호출하지 않음)

```bash
curl -X POST http://localhost:8000/api/v1/chat \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <BE 사용자 토큰>" \
  -d '{"question": "Java 5년 이상 개발자 찾아줘", "askedAt": "2026-12-11"}'
```

### Docker로 실행 (4~5단계 대신)

```bash
docker build -t jevra-ai:local .
docker run -d --name jevra-ai-local --env-file .env -p 8001:8000 jevra-ai:local
curl http://localhost:8001/health
```

- 컨테이너 안의 `localhost`는 컨테이너 자신 → 같은 PC의 BE는 `.env`의 `localhost:8080`을 모두 `host.docker.internal:8080`으로 변경

| 기타 | 내용 |
| --- | --- |
| 검사 (CI) | PR·`develop` push → 이미지 빌드 → 컨테이너 `/health` 검사 (`build.yaml`) |
| 배포 (CD) | 수동 실행(`workflow_dispatch`, 과거 `main` push 자동 배포) → ECR push (`<ECR_REPOSITORY>:ai-<SHA>`) → EKS에 `k8s/ai.yaml` apply → rollout 확인 (`deploy.yml`, [docs/deployment.md](docs/deployment.md)) |
| 모듈 실행 | `python -m src.pipeline`처럼 패키지 모듈로 실행 ([import 규칙](docs/package_imports.md)) |

<details>
<summary><b>정규화 · 평가 명령</b></summary>
<br />

```bash
# 정규화
python -m src.preprocess.run data/generated/*.md --out out   # 파싱·전처리
python -m src.pipeline data/generated/V072.md --out out       # 전체 흐름 (Jev 호출)

# 정규화 평가 (개발용)
python -m eval.candidates               # 규칙 정확도 · 후보 적중률
python -m eval.judge --all --model jev  # 기준값별 자동화율 · 정밀도 · 위험 오류
python -m eval.pipeline                 # 전체 흐름 + 정답지 대조
python -m eval.calibration              # 유형별 확신도 보정

# 챗봇 평가 (개발용 · 검증용은 합계만)
python -m eval.compare                  # 세트별 요약
python -m eval.questions --set dev2     # 한 세트 자세히
python -m eval.chat_stages --sets dev dev2   # 단계별 정확도 · 시간 · 비용
python -m eval.recommend_rules          # 추천 수치 대조 · 민감도

# 단위 테스트
python -m unittest discover -s tests -t .
```

| 규칙 | 내용 |
| --- | --- |
| 시험용 데이터 | `data/test/` · `data/questions/test.jsonl`은 최종 1회용, 개발 중 실행 금지 |
| 정답지·질문 세트 | 평가에만 사용, 프롬프트에 넣지 않음 |
| 캐시 | `out/cache/`에 저장, 같은 질문은 재호출 없음 (`out/`은 저장소 제외) |
| Gemini 무료 키 | 학습에 쓰이므로 가상 프로필에만 |

### 데이터 보안 및 외부 AI API 사용 주의사항 (PIPC 기준)

- 본 저장소에 포함된 프로필·질문셋·정답지는 모두 **자체 생성한 가상·합성 데이터**이며 실제 개인정보나 사내 비공개 문서를 포함하지 않습니다.
- 외부 AI API(Jev·OpenAI 등)를 연결해 실행할 때는 **개인 신상정보(실명·주민등록번호·연락처), 재무·인증 정보(비밀번호·API 키), 회사 내부 비공개 문서를 그대로 입력하지 마세요.**
- 사용하는 외부 AI API 계정의 **모델 학습 활용 미사용(Opt-out / Zero Data Retention) 및 기록 저장 설정**을 반드시 사전에 확인하세요.

</details>

<br />

## Team JevRA

| 담당 | 내용 |
| --- | --- |
| 정규화 | 파싱 · 전처리 · Jev 판정 · HR 별칭 |
| 챗봇 | 질의 해석 · 도구 · 규칙 기반 추천 |
| 데이터·평가 | 가상 데이터·정답지 생성 · 실험 |

<!-- 팀원 이름·역할·개발 기간은 확인된 정보로 추가합니다. -->

| 문서 | 링크 |
| --- | --- |
| 실험 | [실험 기록](experiments/README.md) |
| 정규화 | [기준](docs/normalization_policy.md) · [전처리 결과](docs/preprocess_output.md) · [정규화 결과](docs/normalize_output.md) |
| 챗봇 | [질의 해석 명세](docs/chatbot_query.md) · [질문 세트](docs/question_set.md) |
| 운영 | [배포](docs/deployment.md) |
