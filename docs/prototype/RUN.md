# 챗봇 프로토타입 실행·검증

이슈 #117 / JEV-181의 검토용 구현이다. 현재 코드는 12/3 17:29 통합 구현으로 복원한 버전이며, 기존 `main.py` API 대신 별도 서버를 실행한다. 운영 배포·인증 연결은 포함하지 않는다.

## 설치 및 설정

저장소 루트에서 가상환경을 준비한다.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
cp .env.example .env
```

`.env`에 실제 값을 직접 설정한다. 파일은 Git에서 제외되며 UI로 전송하지 않는다.

- `CHATBOT_LLM_API_KEY`: 도구 호출을 지원하는 OpenAI 호환 제공자 키
- `CHATBOT_LLM_MODEL=gpt-4o-mini`
- `CHATBOT_LLM_URL=https://api.openai.com/v1/chat/completions`
- `TYPESAFE_API_KEY`: Jev 키. 모델 설정은 `config/models.yml`을 사용한다.

챗봇 키가 없으면 `GENERATOR_LLM_*` 설정을 사용한다. 현재 복원 transport는 chat/completions 전용이며 모든 모델 계열의 인자나 Responses API를 지원하지 않는다.

그래프 export는 별도로 준비해야 한다. `nodes`, `links` 배열과 Employee/Project/Skill 노드 및 참여 관계를 포함하는 제공 export 형식을 사용한다. 테스트의 최소 형식 예시는 `tests/test_prototype_data.py`를 참조한다. 이 브랜치에 개인 로컬 graph-export, 전체 정규화 그래프, 모델 응답 캐시는 포함하지 않는다.

## 백엔드 실행

```sh
PROTOTYPE_ENV_FILE="$PWD/.env" \
PROTOTYPE_GRAPH_PATH="/absolute/path/to/graph-export.json" \
PROTOTYPE_PROFILES_PATH="$PWD/data/generated" \
PROTOTYPE_SCORING=noul \
.venv/bin/python -m prototype.server
```

개발 서버는 `127.0.0.1:8001`에 바인딩하고 `prototype/` 변경 시 reload한다. `PROTOTYPE_PORT`로 포트를 바꿀 수 있다. `.env` 경로를 위처럼 명시하면 원래 개발 환경의 파일 경로에 의존하지 않는다. 그래프 경로도 반드시 명시한다.

```sh
curl http://127.0.0.1:8001/api/prototype/health
```

health는 서버 초기화와 설정 존재 여부를 보여준다. 키 인증·실모델의 응답 품질을 검증하지 않는다.

프런트는 별도 Client 프로토타입이다. Client의 `web/prototype.html`과 `vite.prototype.config.ts`를 사용하고 `/api/prototype` 요청을 이 서버로 프록시한다. 해당 파일들은 AI 저장소에 포함하지 않는다. 기존 Client 연동 API와 통합할 계약·인증 방식은 별도 합의가 필요하다.

## 요청·응답

- `POST /api/prototype/chat`
- 요청: `question`, `askedAt`(YYYY-MM-DD), `conversationId`, 선택적 `history`
- 응답: `type`(answer/clarify/notice), `message`, `results`, `criteria`, `trace`, `interpretedConditions`, `visualizationStatus`, `execution`
- 선택적 응답: `scatter`, `distributions`, `focusEmployeeIds`
- 직원 식별자는 `employeeId`다. 원문 경력 Markdown은 서버가 반환할 수 있다.
- 대화는 프로세스 메모리에만 보관한다. 재시작 후 새 `conversationId`로 테스트한다. 요청 history는 현재 Agent의 세션 저장을 대체하지 않는다.

## 현재 동작

- LLM이 검색·근거 조회·평가·집계·비교·재질문 도구를 선택하고 서버가 순서대로 실행한다.
- 필수 조건으로 검색하고 표시 인원과 평가 후보 범위를 구분한다. 기본 표시 인원은 10명이다.
- 기본 `noul` 모드는 판단 항목별 Jev Noul 0~100%를 사용한다. `count`는 프로젝트 수/임시 척도 비교 실험 모드다.
- 조건이 여러 개인 검색은 코드로 프로젝트 수 평가·정렬·산점도를 만들 수 있다. 이 동작은 복원본에 포함돼 있다.
- 인원·분포·평가표는 서버 데이터로 생성한다. 비교 설명 등의 일부 문장은 모델이 작성한다.
- Jev 판단은 직원 ID 순 앞 60명까지가 기본이다. `PROTOTYPE_JEV_LIMIT`으로 조정하며 넘는 후보는 평가 실패로 표시한다. 전체 후보를 공정하게 평가한 순위라는 뜻은 아니다.
- 최대 2회 재질문은 카운터와 LLM 지침으로 처리한다. 모든 조건 부족·위임 표현을 서버가 의미적으로 강제 판별하는 구현은 아니다.

## 검증

네트워크 없는 회귀 테스트:

```sh
.venv/bin/python -m unittest discover -s tests -p 'test_prototype*.py'
```

복원본에서 프로토타입 75개 테스트 통과. 이슈 브랜치의 전체 검사(`python -m unittest discover -s tests`)는 161개 실행, 실패 0개, skip 1개다. 모델 대역과 작은 데이터로 코드의 동작을 확인하며, 실제 LLM 의미 해석 정확도를 보장하지 않는다.

실모델 호출은 비용이 발생한다. 별도 승인/예산이 있는 환경에서만 아래 예시를 실행한다.

```sh
.venv/bin/python -m prototype.smoke \
  --question 'Java 사용 경험 있는 사람 3명 찾아줘' \
  --question '그중 앞의 두 사람 경력 비교해줘'
```

서버·프런트 프록시를 확인할 때는 `--url http://127.0.0.1:5174/api/prototype/chat`을 추가한다. `smoke`, `diagnostics`, `noul_compare`는 실모델을 호출할 수 있고 결과는 Git에서 제외한 `out/`에 저장한다.

## 한계와 과거 평가

- 질문에 없는 필터 추가, 판단 조건의 필터화, 평가 기준 분할 누락 등 모델 해석 오류가 남아 있다.
- 역할 목록의 AND 처리, 이번 검색과 이전 결과의 집계 범위 혼동, 잘못된 최종 JSON 형식, 평가 도구를 포함한 전체 deadline 강제 등 과거 리뷰의 문제도 복원 상태에서는 해결됐다고 간주하지 않는다.
- Noul의 낮은 값은 근거 부재와 미충족을 별도로 분리하지 않는다. 확률의 교정·실제 업무 성공률을 검증한 것이 아니다.
- 그래프 누락과 경력 원문 불일치가 있으므로 검색 0명을 실제 경험 부재로 단정하지 않는다.
- `REPORT-2026-12-04.md`, `model-eval/summary.md`는 복원 전 실험의 결과다. 현재 코드의 실모델 품질 재측정 결과가 아니다.
- `HANDOFF.md`, `ISSUES_AND_CAUSES.md`, `decisions.md`의 오늘 변경 기록은 과거 실험 이력으로 보관한다. 오늘 실험 소스와 전체 원시 산출물은 이번 브랜치에 포함하지 않는다.
