# 챗봇 질의 해석 (query / clarify / notice)

사용자 질문을 BE가 검색할 수 있는 조건(`query`)으로 바꾸거나, 되묻기(`clarify`)·안내(`notice`)로 답합니다. **질의 해석·정규화는 Jev와 규칙**이 하고, LLM은 되물을 때 문장만 씁니다 (JEV-118). 답변 문장은 만들지 않습니다: BE가 `query`로 DB를 조회해 결과를 그대로 보여 줍니다.

서버: `POST /api/v1/chat` ([main.py](../main.py)). 요청 `{conversationId, askedAt, question, history?, pending?}`, 응답은 항상 200 (요청 JSON이 깨졌거나 `question`·`askedAt`이 없으면 400 `INVALID_INPUT`).

```python
import sys; sys.path.insert(0, "src/chatbot")
from query import respond
respond({"question": "5월에 투입 가능한 자바 개발자 있어?", "askedAt": "2026-11-25", "history": [], "pending": None})
```

```bash
python eval/compare.py                 # 개발용·개발용2·검증용 요약
python eval/questions.py --set dev2    # 한 세트 자세히 (틀린 예시 포함)
python -m unittest tests/test_chatbot_query.py
```

## 흐름 (`src/chatbot/query.py`)

| 단계 | 하는 일 | 코드 |
|---|---|---|
| 입력 검사 | 빈 입력·2자 미만·500자 초과 → `INVALID_INPUT` | `respond` |
| 첫 Jev 요청 | 분기(`QUERY` / `CLARIFY_PURPOSE` / `CLARIFY_TARGET` / `OUT_OF_SCOPE`)·intent·낱말 라벨을 한 번에. 범위 밖(채용·교육 질문 포함)이면 `notice` | `ask` |
| 낱말 라벨 (Jev) | 낱말마다 "어느 종류(기술·고객사·도메인·일·사람 이름) 이름의 첫 낱말(B) / 이어지는 낱말(I) / 해당 없음(O)". 이어지는 같은 종류 낱말을 묶어 조각으로. 보기별 확률로 판단: O가 아닐 확률 0.4 이상이면 이름 낱말(낯선 이름도 잡음), 종류 확률 0.2 이상인 종류는 모두 연결해 봄. 끝의 "직무"·"스킬셋"은 뗌 | `words` `ask` `pick` |
| 조각 정리 (규칙) | 조사·일반어·연도 낱말 떼기, 일(work) → 역할·직무·스킬셋 (꾸밈말 없는 "개발자"·"아키텍트"는 판정 없이 직무 J05·J03, "○○ 직무"·"○○ 스킬셋" 표시, 역할·스킬셋 둘 다인 이름(PMO)은 "스킬셋"이라고 적혔을 때만 스킬셋), 표준 역할 이름 사전, 긴 조각 안의 짧은 조각 빼기 | `clean` `kinds_for` `conditions` |
| 프로젝트 (Jev) | 3~8단어 구간과 글자가 비슷한 표준 프로젝트 상위 3개를 보기로 "질문이 가리키는 프로젝트는?" (확신 0.5 이상: 보기가 비슷한 3개 + 없음뿐이라 다른 연결보다 낮게) | `project_link` |
| 표준 항목 연결 (Jev) | 정규화와 같은 전처리·규칙·후보 검색·판정. 실패하면 헷갈리기 쉬운 종류로 다시. 다른 질문의 답은 재사용하지 않음 | `link` `_judge` |
| 연결 확인 | 확정 못 했지만 후보가 있으면 후보 중 선택 되묻기 (`about: candidate`, 이미 조건에 든 후보는 빼고 최대 3개). 이번 질문의 조건이 하나도 연결되지 않으면 `NOT_FOUND`. 일부만 못 찾으면 나머지로 검색 | `linked_or_ask` |
| 규칙 | 기간(askedAt 기준), 끝난 프로젝트, N년 차 이상, N명, 이전 조건 합치기, 보유기술 ID 채우기 | `build_query` |
| 되묻기 | 분기가 목적·대상 모호면 되물을 문장은 LLM이 씀 (`CHATBOT_LLM_*`, 실패하면 정해 둔 문구), 보기는 정해 둔 것. 2번을 넘으면 `TOO_MANY_CLARIFY`. Jev 호출 실패는 `TEMPORARY_ERROR` | `clarify` `clarify_question` |

intent는 7개입니다 (채용 `hiring_needs`·교육 대상 `training_targets`는 MVP에서 빠져 범위 밖 안내).

### clarify, notice

```json
{"type": "clarify", "about": "purpose", "question": "어떤 목적으로 찾으세요?",
 "options": [{"label": "신규 프로젝트 투입", "intent": "available_staff"}, {"label": "단기 지원", "intent": "short_term_support"}, ...],
 "resolved": [...],
 "pending": {"intent": null, "filters": {"skillIds": ["S001"], "memberSkillIds": ["MS132", "MS160"]}, "target": {},
             "clarify": "purpose", "clarifyCount": 1}}

{"type": "notice", "reason": "OUT_OF_SCOPE"}
```

```json
{"type": "clarify", "about": "candidate", "question": "\"NEW ITO 사업 1차\"는 어느 것을 말씀하시나요?",
 "options": [{"label": "NEW 2011년 ITO 사업 1차", "field": "projectIds", "standardId": "P1903"},
             {"label": "NEW 2016년 ITO 사업 1차", "field": "projectIds", "standardId": "P1483"}],
 "resolved": [...],
 "pending": {"intent": "project_review", "filters": {"roleIds": ["R18"]}, "target": {}, "clarify": "candidate", "clarifyCount": 1}}

{"type": "notice", "reason": "NOT_FOUND"}
```

**`pending` (요청·응답 공통, 명세에 넣을 칸)**: 되묻는 동안 그때까지 알아낸 조건입니다. AI는 대화를 저장하지 않으므로, BE는 clarify 응답의 `pending`을 보관했다가 사용자 답과 함께 다음 요청에 **그대로** 실어 보냅니다. 되묻기가 아닌 응답(query·notice)이 오면 버립니다.

| 칸 | 뜻 |
|---|---|
| `intent` | 아는 목적 (목적을 되물으면 `null`, 후보 선택이면 그 목적) |
| `filters` · `target` | 지금까지 확정한 조건 (query와 같은 모양) |
| `clarify` | 무엇을 되물었는지: `purpose` 목적 / `target` 대상 / `candidate` 후보 중 선택 |
| `clarifyCount` | 되물은 횟수. 2번을 넘기면 `TOO_MANY_CLARIFY` |

사용자가 보기를 고르면 그 보기의 `label`을 다음 `question`으로 보내면 됩니다 (목적 보기는 목적 이름, 후보 보기는 표준 이름 그대로라 바로 연결됨). `about: target`이면 `options`는 비어 있습니다.

`notice.reason`: `OUT_OF_SCOPE`(범위 밖, 채용·교육 질문 포함) · `NOT_FOUND`(질문 속 조건을 하나도 표준 항목에 연결하지 못함) · `INVALID_INPUT` · `TOO_MANY_CLARIFY` · `TEMPORARY_ERROR`.

## 칸

| 질문 속 표현 | query 칸 | 연결 유형 (정규화) |
|---|---|---|
| 기술 | `filters.skillIds` + 같은 이름의 `memberSkillIds` | SKILL |
| 역할 ("PM 해본", "데이터 엔지니어", "시스템 아키텍트") | `filters.roleIds` | ROLE |
| 직무 ("○○ 직무", 꾸밈말 없는 "개발자"·"아키텍트") | `filters.jobIds` | JOB |
| 스킬셋 ("○○ 스킬셋") | `filters.skillsetIds` | SKILLSET |
| 도메인 (일반 표현은 해당 표준 전부: "금융" → D07·D08) | `filters.domainIds` | DOMAIN |
| 고객사 (연결된 프로젝트 이름 속 고객사는 제외) | `filters.clientIds` | CLIENT |
| 프로젝트 | `filters.projectIds` | PROJECT |
| "~와 비슷한" 기준 프로젝트 | `target.similarToProjectId` | PROJECT |
| 사람 이름 | `target.employeeName` (연결 안 함, BE가 구성원 ID로 바꿈) | - |
| 투입 가능 시점 ("5월", "다음 달") | `filters.availability {from, to}` | - |
| 수행 시기 ("작년", "2022년") | `filters.period {from, to}` | - |
| 끝난 프로젝트 | `filters.projectStatus: "ended"` | - |
| "N년 차 이상" | `filters.minCareerYears` + `careerScope: "total"` | - |
| "N명" | `limit` (없으면 20) | - |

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

## 이어지는 질문, 되묻기 답

- `pending`이 있으면 (되물은 뒤 답) 그 `filters`·`target`·`intent`에 이번 답의 조건을 더합니다.
- 없으면 `history`의 마지막 assistant 턴 `query`에 더합니다 ("그중에 자바 되는 사람만").
- 첫 Jev 요청에는 이전 대화 6턴과 이전 조건 칸 이름을 주고, 낱말 라벨은 이번 질문에 새로 나온 것만 이름으로 보게 합니다.

## 평가

| 세트 | 쓰임 |
|---|---|
| 개발용 `dev` 118, 개발용2 `dev2` 150 (교육·채용 문항은 범위 밖이라 개발용에서 뺌) | 틀린 문항을 보고 고침 |
| 검증용 `val` 150 | 합계만 (`python eval/compare.py`). 오르지 않거나 틀린 ID가 늘면 버림 |
| 시험용 `test` 150 | 고도화를 마친 뒤 새로 만든 것으로 한 번만, 합계만 (뼈대 검토는 다른 사람) |

정답은 예전 동작 기준이라 후보 선택 되묻기와 `NOT_FOUND`도 오답으로 셉니다. 만드는 방법은 `docs/question_set.md`.

**JEV-118 시작점 (2026-11-26, Jev만 쓰는 운영 코드)**

| `python eval/compare.py` | 개발용 | 개발용2 | 검증용 |
|---|---|---|---|
| 완전 일치 | 76.7% | 77.3% | 76.0% |
| query 완전 일치 | 72.8% | 74.6% | 73.0% |
| 응답 type 정답 | 84.7% | 89.3% | 89.3% |
| 틀린 ID | 2 | 3 | 3 |

## 이력

- JEV-104·105: 처음에는 분기만 Jev, 조건 뽑기는 LLM(gpt-4o-mini)이었습니다. LLM 없는 방식(Jev 조각 선택 + 규칙)을 실험으로 함께 만들어 비교했습니다 (검증용 LLM 84.7% / Jev 76.7%, 시험용 LLM 82.0%).
- JEV-118: 질의 해석을 Jev 방식으로 바꾸고 이 방식을 고도화합니다. LLM 질문 해석 프롬프트는 지웠고, LLM은 되묻는 문장에만 남겼습니다.
- 평가 재현: 챗봇은 다른 질문의 Jev 답을 재사용하지 않습니다 (`judge_row(..., reuse=False)`). 같은 코드면 같은 점수가 나옵니다.

**고도화 기록**

| 고친 것 | 개발용 | 개발용2 | 검증용 | 틀린 ID (dev / dev2 / val) |
|---|---|---|---|---|
| 시작점 | 76.7% | 77.3% | 76.0% | 2 / 3 / 3 |
| ① "자바 개발자" 나누기, 꾸밈말 없는 직군은 바로 직무 | 76.7% | 78.0% | **77.3%** | 2 / 3 / 3 |
| ② 조각 고르기 → 낱말 라벨 (BIO) | 79.3% | 84.7% | **80.0%** | 1 / 3 / 5 |
| ③ 교육 대상 목적 빼기 (채용처럼 범위 밖), 개발용에서 교육·채용 32문항 뺌 (150 → 118) | 80.5% | 84.7% | **81.3%** | 1 / 1 / 4 |
| ④ 프로젝트 고르기 확정 기준 0.8 → 0.5 | 80.5% | 86.0% | **82.7%** | 1 / 0 / 2 |
| ⑤ 이어지는 질문은 앞 목적 유지, 사람 이름 자르기 | 83.9% | 89.3% | **85.3%** | 1 / 0 / 2 |

- ① 버린 것: 확정 못 한 역할을 챗봇 전용 Jev 질문(역할 23개 보기)으로 다시 묻기. 이 방식의 역할 표기에는 잘못 자른 조각("Engineering 직무", "Go 8 전문")이 섞여 틀린 ID가 개발용 2 → 8로 늘었습니다.
- ② 조각(1~4단어 구간)을 보기로 주고 고르게 하면 경계가 한 낱말씩 틀린 조각("정지연이 공공 Domain", "달에 TMS", "AI 직무")이 골라지고, 열린 일반어 목록(`STOP`)으로 뒤에서 고쳐야 했습니다. 낱말마다 라벨을 붙이면 경계를 Jev가 정합니다 (챗봇 조건 뽑기·개체명 인식의 표준 방식). 조각 더 고르기 요청이 없어져 Jev 호출이 질문당 2.6번 → 1.6번 (개발용2).
  - 받아들이는 기준 중 둘을 넘겼지만 받아들임 (사용자 결정): 개발용2 − 검증용 차이 +0.7 → +4.7%p (개발용2를 보며 라벨 설명·확률 기준·표시어·PMO를 고침), 검증용 틀린 ID 3/105 → 5/117 (연결 수도 늘어 비율 2.9% → 4.3%). 틀린 ID 줄이기는 다음 과제.
  - 함께 지운 규칙: 직군 앞에 붙은 다른 조건 떼기 ("자바 개발자" → 개발자). 낱말 라벨이 이미 나눠서 빼도 점수가 같음. 빼 보고 남긴 규칙(빼면 점수가 떨어짐): 일반어 목록, 꾸밈말 합치기, 표준 역할 이름 사전, "○○ 스킬셋/직무" 앞 구간, 긴 조각 안의 짧은 조각 빼기.
- ③ Jev 보기(목적·분기 설명)를 바꾸면 같은 요청의 낱말 라벨 답까지 흔들려 개발용2가 ±4%p 움직였습니다. 범위 밖 설명에 "교육이 필요한 사람 찾기"처럼 흔한 말을 넣으면 "꼭 필요해", "찾고 있는데"까지 범위 밖으로 가서, "누가 교육을 받아야 하는지(교육 대상 선정)"로 좁혔습니다.
- ④ 프로젝트 이름 속 고객사가 따로 조건으로 잡히던 문제 ("KT 2016년 통합" → 고객사 KT): Jev가 정답 프로젝트를 골라도 확신이 0.5~0.8이라 확정을 못 했음 (개발용·개발용2에서 이 구간 2건 모두 맞음, 0.5 미만은 3건 중 1건). 이름이 표준과 정확히 같으면 바로 확정하는 규칙도 넣어 봤지만, 더 긴 다른 프로젝트 이름 안의 짧은 이름을 확정해 틀린 ID가 생겨 뺌. 기준을 정할 때 검증용 문항까지 넣어 집계한 실수가 있었음 (구간별 개수만 나왔고, 기준은 개발용·개발용2 수치로 정함).
- ⑤ 이어지는 질문(history·pending에 앞 목적이 있음)은 앞 목적을 쓰고, Jev가 확신 0.8 이상으로 다른 목적을 고를 때만 바꿈 (개발용·개발용2 이어지는 질문 18개 정답이 모두 앞 목적, Jev가 다르게 고른 5개는 확신 0.43~0.59). 평가셋에 대화 도중 목적을 바꾸는 질문이 없어 0.8 기준은 재 보지 못함. 사람 이름은 조각의 첫 한글 낱말을 질문 속 원래 낱말로 되살려 조사를 한 번만 뗌 ("박우도의" → 박우도, 두 번 떼면 '도'까지 잘림), 한글 2~4자가 아니면 이름이 아님 ("AA로", "Kartae"). 받아들이는 기준 중 차이(개발용2 − 검증용)가 +3.3 → +4.0%p로 조금 벌어졌지만 검증용 +2.6%p·틀린 ID 같음이라 받아들임 (사용자 결정).
- 「○○ 직무」 구간 안의 도메인 조각 남기기 ("텔레콤 쪽 Architect 직무")도 해 봤지만 버림: 개발용2 +2.0%p였지만 검증용 틀린 ID 2 → 3~4, 차이 +4.7~5.3%p. 이 고도화에서 검증용을 두 번 봄.
- 해 봤지만 버린 것 (③ 뒤, 운영판 80.5 / 84.7 / 81.3%, 틀린 ID 1 / 1 / 4 기준)
  - Jev 2번 구조: Jev 1(분기·목적·낱말 라벨, 범위 밖만 씀) → 조각마다 후보(작은 목록은 전체, 기술·프로젝트는 글자 유사 5개) → Jev 2(분기 다시 + 조각별 후보 고르기 + 프로젝트). 검증용 82.7%(+1.4), 응답 type 96.0%였지만 틀린 ID 4 → 6, Jev 호출 1.6 → 2.15번. "범위 안/밖" 두 보기만 물으면 "그 사람 어때?"까지 범위 밖으로 가서 개발용 65%. Jev 2는 정답을 골라도 확신이 낮아(0.5~0.77) 확정 기준을 0.5로 낮춰야 했음.
  - 분기를 찾은 조건을 본 뒤 다시 판단 (B): 300문항 중 2개만 바뀜 (1개 맞고 1개 틀림). Jev 호출만 1번 늘어 버림. 위 2번 구조의 type 정답률 상승은 분기가 아니라 표준 연결 변화 때문.
  - 목록이 작은 종류(역할·직무·스킬셋·도메인·고객사)는 정규화 판정 대신 목록 전체 + NONE에서 고르기: 정답을 골라도 확신이 낮아(1금융권 → 제1금융 0.68, 텔레콤 → 통신 0.76) 후보 되묻기로 빠짐. 기준 0.8이면 79.7 / 82.7%·틀린 ID 4 / 5, 0.5면 틀린 ID 5 / 9. 일반어 "기술"을 고객사로 다시 물으면 질문의 다른 고객사를 확신 0.9 이상으로 고름. 정규화 판정(후보를 좁히고 판정 기준과 함께 물음)이 확신이 더 높게 나옴.
