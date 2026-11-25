# 챗봇 질의 해석 (query / clarify / notice)

사용자 질문을 BE가 검색할 수 있는 조건(`query`)으로 바꾸거나, 되묻기(`clarify`)·안내(`notice`)로 답합니다. 응답 형식은 챗봇 API 명세와 같습니다. **LLM은 쓰지 않습니다** (Jev와 규칙만).

```python
import sys; sys.path.insert(0, "src/chatbot")
from query import respond
respond({"question": "5월에 투입 가능한 자바 개발자 있어?", "askedAt": "2026-11-25", "history": [], "pending": None})
```

```bash
python eval/questions.py              # 개발용 평가셋 150개 채점 (query·clarify·notice)
python eval/questions.py --limit 10   # 앞 10개만
python eval/questions.py --method llm # 비교용: 이전 방식 (LLM 질문 해석, eval/llm_method.py). 시험용 비교 후 지움
python -m unittest tests/test_chatbot_query.py
```

Jev 답은 `out/cache/judge`에 저장합니다 (같은 요청은 다시 부르지 않음).

## 흐름

```
질문 ─▶ ⓪ 첫 Jev 요청: 분기 + intent + 조각 선택 ─┬─ 범위 밖 ───────────────────────────────▶ notice
                                                 └─ 검색 / 되묻기 ─▶ ① 조각 더 고르기 (Jev)
                                                        ─▶ ② 조각 정리 (규칙) ─▶ ③ 표준 항목 연결 (Jev) ─▶ ④ 규칙·합치기 ─▶ query
                                                                                                         └ 되묻기면 ▶ clarify (확정한 조건은 pending)
```

| 단계 | 하는 일 | 코드 |
|---|---|---|
| ⓪ 첫 요청 | Jev 요청 한 번에 세 가지를 묻습니다. 분기(`QUERY` / `CLARIFY_PURPOSE` 목적 없음 / `CLARIFY_TARGET` 가리키는 대상을 모름 / `OUT_OF_SCOPE` 급여·인사평가·개인정보·잡담 등), intent, 조각 선택. 문맥은 이전 대화 6턴과 되물은 내용 | `ask(first=True)` |
| 조각 선택 | 질문을 1~4단어 조각으로 잘라(조사를 뗀 형태도) 선택지로 줍니다. 종류마다 "이 질문에서 ○○에 해당하는 조각은?" 종류는 기술 · 고객사 · 도메인 · 일(역할·직무·스킬셋) · 사람 이름 | `spans`, `ask` |
| ① 더 고르기 | 고른 조각(과 겹치는 조각)을 빼고 한 번 더 물어 두 번째 조건을 찾습니다. 일이 둘이면 한 번 더 | `pick` |
| ② 조각 정리 | 조사·일반어를 떼고, 일은 표시 단어로 역할·직무·스킬셋 중 하나로 정합니다. 놓친 것을 규칙으로 더합니다 (아래 표) | `clean`, `kinds_for`, `conditions` |
| ③ 표준 항목 연결 | 정규화와 같은 전처리 → 호출 전 규칙 → 후보 검색 → Jev 판정 → 자동 확정 기준. 질문 문장이 Jev의 문맥으로 들어갑니다. 별칭은 읽지도 쓰지도 않습니다. 실패하면 다른 종류로 다시 | `link`, `_judge` |
| ④ 규칙·합치기 | 기간·끝난 프로젝트·N년 차·상위 N명, 보유기술 ID 채우기, 이전 조건 합치기 | `build_query` |
| 응답 | 분기에 따라 query / clarify / notice. 빈 질문·500자 초과는 `INVALID_INPUT`, Jev 호출 실패는 `TEMPORARY_ERROR`, 되묻기 2번 초과는 `TOO_MANY_CLARIFY` | `respond` |

Jev 요청 수: 범위 밖 1번, 검색 2~3번 (첫 요청 + 더 고르기) + 연결.

### clarify, notice

```json
{"type": "clarify", "about": "purpose", "question": "어떤 목적으로 찾으세요?",
 "options": [{"label": "신규 프로젝트 투입", "intent": "available_staff"}, {"label": "교육 대상", "intent": "training_targets"}, ...],
 "resolved": [...],
 "pending": {"intent": null, "filters": {"skillIds": ["S001"], "memberSkillIds": ["MS132", "MS160"]}, "target": {},
             "clarify": "purpose", "clarifyCount": 1}}

{"type": "notice", "reason": "OUT_OF_SCOPE"}
```

BE는 `pending`을 보관했다가 사용자 답과 함께 다음 요청에 그대로 실어 보냅니다. `about: target`이면 `options`는 비어 있습니다.

## 칸

| 질문에서 찾는 것 | 찾는 방법 | query 칸 | 연결 유형 (정규화) |
|---|---|---|---|
| 기술 | 조각 선택 | `filters.skillIds` + 같은 이름의 `memberSkillIds` | SKILL |
| 역할 ("PM 해본", "데이터 엔지니어") | 조각 선택(일), 표준 역할 이름 그대로인 구간 | `filters.roleIds` | ROLE |
| 직무 ("○○ 직무", 꾸밈말 없는 "개발자"·"아키텍트") | 조각 선택(일) + 표시 단어 | `filters.jobIds` | JOB |
| 스킬셋 ("○○ 스킬셋", 스킬셋 이름 그대로) | 조각 선택(일) + 표시 단어 | `filters.skillsetIds` | SKILLSET |
| 도메인 | 조각 선택 | `filters.domainIds` | DOMAIN |
| 고객사 | 조각 선택 | `filters.clientIds` | CLIENT |
| 프로젝트 | 3~8단어 구간 중 표준 프로젝트와 글자가 비슷한 것 (Jev 없음) | `filters.projectIds` | PROJECT |
| "~와 비슷한" 기준 프로젝트 | 프로젝트 + 질문에 "비슷" | `target.similarToProjectId` | PROJECT |
| 사람 이름 | 조각 선택 | `target.employeeName` (연결 안 함, BE가 구성원 ID로 바꿈) | - |
| intent | 첫 요청 | `intent` | - |
| 투입 가능 시점 ("5월", "다음 달") | 규칙 | `filters.availability {from, to}` | - |
| 수행 시기 ("작년", "최근 3년") | 규칙 | `filters.period {from, to}` | - |
| 끝난 프로젝트 ("끝난", "종료") | 규칙 | `filters.projectStatus: "ended"` | - |
| "N년 차 이상" | 규칙 | `filters.minCareerYears` + `careerScope: "total"` | - |
| "N명" | 규칙 | `limit` (없으면 20) | - |

### 기간 (askedAt 기준)

| 표현 | 2026-11-25에 물으면 |
|---|---|
| 다음 달 / 이번 달 | 2026-12 / 2026-11 |
| 5월 (이미 지난 달) | 2027-05 |
| 12월 (아직 안 온 달) | 2026-12 |
| 2028년 3월 / 내년 3월 | 2028-03 / 2027-03 |
| 작년 / 2022년 | 2025-01 ~ 2025-12 / 2022-01 ~ 2022-12 |
| 최근 3년 | 2023-11 ~ 2026-11 |

### resolved (화면에 "이렇게 이해했어요"로 보여 줄 것)

```json
[{"text": "자바", "field": "skillIds", "standardIds": ["S001"], "status": "linked", "confidence": 1.0, "suggestions": [], "hrReason": null},
 {"text": "EugTech", "field": "clientIds", "standardIds": [], "status": "unresolved", "confidence": 0.57,
  "suggestions": [{"standardId": "C25", "name": "유진테크", "probability": 0.57}], "hrReason": "LOW_CONFIDENCE"},
 {"text": "홍길동", "field": "employeeName", "standardIds": [], "status": "name"}]
```

| status | 뜻 | 조건에 넣나 |
|---|---|---|
| `linked` | 자동 확정 (정규화와 같은 기준: 0.8, 프로젝트 0.7) | 넣음 |
| `unresolved` | 표준에 없거나 확신 부족. `confidence`와 `suggestions`(확신 0.5 이상일 때 후보) 같이 | **안 넣음** (틀린 ID로 거르는 것보다 조건을 빼는 쪽) |
| `excluded` | 대상 아님 (자사, 직책만), 또는 연결된 프로젝트 이름 속 고객사 (`hrReason: IN_PROJECT_NAME`) | 안 넣음 |
| `name` | 사람 이름 | `target.employeeName` |

## 조각 정리 규칙 (코드)

평가셋 문장은 Jev 질문에 넣지 않았습니다.

| 규칙 | 예 |
|---|---|
| 조각 선택 확신 0.4 이상만 (고른 조각은 연결 Jev가 다시 검사) | |
| 끝의 조사·일반어는 떼고, 이름 중간에 일반어·연도 낱말이 있거나 중간 단어에 조사가 붙으면 버림 | "데이터 엔지니어 경험" → "데이터 엔지니어", "자바를 쓴 사람" → 버림 |
| 일(역할·직무·스킬셋): 뒤에 "직무"·직군만 쓴 말 → 직무, 뒤에 "스킬셋"·스킬셋 이름 그대로 → 스킬셋, 그 밖 → 역할 | "AI 직무" → 직무, "개발자" → 직무, "백엔드 개발자" → 역할 |
| "○○ 스킬셋·직무" 앞 1~4단어를 그 종류로 연결해 가장 긴 것 (Jev가 놓쳐도) | "금융 스킬셋" → SS20 (도메인 아님) |
| 표준 역할 이름과 글자 그대로 같은 구간은 역할 | "프론트엔드 개발자" |
| 다른 조각 안에 든 짧은 조각은 뺌 | "데이터 엔지니어" 안의 "엔지니어" |
| 프로젝트 구간과 겹치는 조각은 뺌, 연결된 프로젝트 이름 속 고객사는 `excluded` | "[가나물산] 물류 구축" → 프로젝트만 |
| 연결 실패·대상 아님이면 Jev가 함께 고른 종류, 헷갈리기 쉬운 종류 순으로 다시 (고르지 않은 종류는 확신 0.9 이상만) | 고객사 → 기술 → 도메인 |
| 사람 이름으로 고른 조각도 다른 항목으로 확신 0.9 이상 연결되면 그쪽 | "유진테크" → 고객사 |
| 일반 표현은 해당 표준 항목 전부 (도메인), 앞뒤 글자가 더 맞는 항목이 있으면 그것만 | 금융 → D07·D08, "1금융권" → D07 |
| 끝의 "프로젝트"는 떼고 연결 | |
| intent가 `employee_search`인데 고객사·기준 프로젝트가 있으면 `similar_experience`, 투입 시점이 있으면 `available_staff` | "가나물산에서 자바 써본 사람" |

## 이어지는 질문, 되묻기 답

- `pending`이 있으면 (되물은 뒤 답) 그 `filters`·`target`에 이번 답의 조건을 더합니다.
- 없으면 `history`의 마지막 assistant 턴 `query`에 더합니다 ("그중에 자바 되는 사람만").
- Jev에는 이전 대화 6턴과 이전 조건 칸 이름을 주고, **이번 질문에 새로 나온 조각만** 고르게 합니다. intent는 이전 대화까지 보고 Jev가 고릅니다.

## 방식 비교 (개발용 평가셋, Jev jev-1.13.0 · 비교 LLM gpt-4o-mini)

intent는 단기 지원(`short_term_support`)과 투입 가능(`available_staff`)을 같은 것으로 채점합니다 (지금 흐름에서 같은 검색).

| 방식 | LLM 호출 | 응답 type 정답 (150) | 전체 완전 일치 (150) | query 완전 일치 (126) | 틀린 ID 확정 |
|---|---|---|---|---|---|
| Jev가 분기·intent·작은 목록 항목별 y/n + 큰 목록만 LLM | | 97.3% | 59.3% | 53.2% | 49 |
| Jev 분기 + LLM 해석 + 연결 Jev (이전) | 136 / 150 | 96.7% | 88.0% | 86.5% | 0 |
| **Jev만: 분기·intent·조각 선택 + 규칙 + 연결 Jev (지금)** | **0** | **96.7%** | **88.7%** | **87.3%** | **0** |

- Jev는 질문 전체를 보고 하나를 고르는 분기는 잘합니다 (범위 밖 12/12, 되묻기 11/12).
- 작은 목록(표준 항목)을 선택지로 주면 Jev가 질문에 없는 것을 추론합니다 ("전력공사" → 도메인 공공). 질문 조각을 선택지로 주면 추론이 사라지고 이름 경계도 잘 잡습니다.
- 개발용으로 여러 번 고친 결과라, 시험용(`--set test`)으로 두 방식을 한 번 비교한 뒤 이전 방식(`eval/llm_method.py`, `src/chatbot/llm.py`)을 지웁니다.

### LLM 없이 조건 뽑기 실험 과정

검색 질문 126개, 칸 6개(기술·고객사·도메인·직무·스킬셋·역할)가 모두 맞은 질문 수입니다.

| 방식 | Jev에게 묻는 것 | 6칸 모두 맞음 |
|---|---|---|
| 이전 (LLM 표기 추출 → 연결 Jev) | 표기 하나 → 표준 ID | 112 |
| ① 표준 항목을 선택지로 | 유형마다 "질문에 나오는 ○○는?" (선택지: 표준 목록 + 없음) | 정밀도 48~76% |
| ② 조각마다 종류 | 질문 조각(1~3단어)마다 "무엇의 이름인가?" | 80 |
| ③ 질문 조각을 선택지로 | 종류마다 "○○에 해당하는 조각은?" (선택지: 조각 + 없음, 두 번째도 한 번 더) | 83 |
| ③ + 사람 이름 칸, 표시 단어 규칙, 다른 종류로 다시 연결 | | 89 |
| ③ + 조각 정리 규칙 전부, 프로젝트 구간 (지금) | | 위 표의 87.3% (8칸·intent·기간 포함) |

## 개발용 평가셋 점수 (지금 방식)

| 지표 | 값 |
|---|---|
| 응답 type 정답 | 96.7% (query 122/126, clarify 11/12, notice 12/12) |
| clarify about · pending 일치 | 91.7% · 91.7% |
| notice reason 정답 | 100% |
| query intent 정답 · 완전 일치 | 96.0% · 87.3% |
| 확정한 연결 중 틀린 ID | **0 / 129** |
| 확정 못 함 (unresolved, 조건에서 빠짐) | 19 |
| LLM 호출 | 0 |

| 칸 | 일치 | ID 정밀도 | ID 재현율 |
|---|---|---|---|
| skillIds | 97.3% | 100% | 97.4% |
| roleIds | 91.3% | 100% | 91.7% |
| jobIds · skillsetIds | 100% | 100% | 100% |
| domainIds | 92.3% | 100% | 94.3% |
| clientIds | 72.2% | 100% | 72.2% |
| projectIds | 75.0% | 100% | 75.0% |
| availability · projectStatus · similarToProjectId | 100% | | |
| employeeName | 92.9% | | |

남은 틀림은 모두 **조건이 빠진 것**이고, 틀린 ID로 거른 것은 없습니다.

- 분기: "○○ 스킬셋 중에", "Middleware, Database Engineering 중"처럼 "중"이 들어간 검색 질문 4개를 대상 되묻기로 보냄. "기술 하나 + 잘할 수 있는 사람"을 검색으로 봄 (정답은 목적 되묻기).
- 표기 변형 고객사를 연결하지 못함: EugTech(유진테크), KTele, 유라코퍼, 철시공, 국립공원공.
- 표준 역할 이름과 다른 역할 표현: "시스템 아키텍트", "모바일 앱 개발".
- "○○ 쪽" 도메인이 다른 조건과 같이 나올 때 놓침: "Global 쪽", "텔레콤 쪽".
- 프로젝트 이름이 표준과 글자가 많이 다를 때 (2개), 이름 끝 글자를 조사로 자름: "민호도" → "민호".

시험용(`--set test`)은 아직 돌리지 않았습니다. 마지막에 한 번만 돌립니다.

## 다음 단계

- 시험용으로 이전 방식과 한 번 비교한 뒤 이전 방식 코드 지우기
- `unresolved`가 있을 때 되물을지, 조건 없이 검색할지 결정 (지금은 조건 없이)
- 답변 작성 (`answer`): 검색 결과를 받아 순위·근거·답변 문장
