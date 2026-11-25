# 챗봇 질의 해석 (query / clarify / notice)

사용자 질문을 BE가 검색할 수 있는 조건(`query`)으로 바꾸거나, 되묻기(`clarify`)·안내(`notice`)로 답합니다. 응답 형식은 챗봇 API 명세와 같습니다.

```python
import sys; sys.path.insert(0, "src/chatbot")
from query import respond
respond({"question": "5월에 투입 가능한 자바 개발자 있어?", "askedAt": "2026-11-25", "history": [], "pending": None})
```

```bash
python eval/questions.py              # 개발용 평가셋 150개 채점 (query·clarify·notice)
python eval/questions.py --limit 10   # 앞 10개만
python -m unittest tests/test_chatbot_query.py
```

LLM 설정은 `.env`의 `CHATBOT_LLM_API_KEY` / `CHATBOT_LLM_MODEL` / `CHATBOT_LLM_URL`(OpenAI 호환)입니다. 비우면 `GENERATOR_LLM_*` 묶음을 씁니다. 같은 요청의 답은 `out/cache/chatbot`에 저장합니다.

## 흐름

```
질문 ─▶ ⓪ 분기 (Jev) ─┬─ 범위 밖 ─────────────────────────────────────────────▶ notice (LLM 없음)
                      └─ 검색 / 되묻기 ─▶ ① 질문 해석 (LLM) ─▶ ② 표준 항목 연결 ─▶ ③ 기간·합치기 ─▶ query
                                                                                          └ 되묻기면 ▶ clarify (확정한 조건은 pending)
```

| 단계 | 하는 일 | 코드 |
|---|---|---|
| ⓪ 분기 | Jev 질문 하나로 `QUERY` / `CLARIFY_PURPOSE`(목적 없음) / `CLARIFY_TARGET`(가리키는 대상을 모름) / `OUT_OF_SCOPE`(급여·인사평가·개인정보·잡담 등) 중 하나를 고릅니다. 문맥은 이전 대화 6턴과 되물은 내용 | `branch` |
| ① 질문 해석 | LLM이 intent 하나와 조건 표기를 **질문 글자 그대로** 뽑습니다. 표준 ID는 만들지 않습니다. 질문에 없는 표기는 버립니다 (지어낸 조건 방지) | `parse` |
| ② 표준 항목 연결 | 정규화와 같은 전처리 → 호출 전 규칙 → 후보 검색 → Jev 판정 → 자동 확정 기준을 씁니다. 질문 문장이 Jev의 문맥(`사용자 질문`)으로 들어갑니다. 별칭은 읽지도 쓰지도 않습니다 | `link` |
| ③ 기간·합치기 | 상대 기간 풀기, 보유기술 ID 채우기, 이전 조건 합치기 | `build_query` |
| 응답 | 분기에 따라 query / clarify / notice. 빈 질문·500자 초과는 `INVALID_INPUT`, Jev·LLM 호출 실패는 `TEMPORARY_ERROR`, 되묻기 2번 초과는 `TOO_MANY_CLARIFY` | `respond` |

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

| LLM이 뽑는 것 | query 칸 | 연결 유형 (정규화) |
|---|---|---|
| 기술 | `filters.skillIds` + 같은 이름의 `memberSkillIds` | SKILL |
| 역할 ("PM 해본", "데이터 엔지니어") | `filters.roleIds` | ROLE |
| 직무 ("○○ 직무", 꾸밈말 없는 "개발자"·"아키텍트") | `filters.jobIds` | JOB |
| 스킬셋 ("○○ 스킬셋") | `filters.skillsetIds` | SKILLSET |
| 도메인 | `filters.domainIds` | DOMAIN |
| 고객사 | `filters.clientIds` | CLIENT |
| 프로젝트 | `filters.projectIds` | PROJECT |
| "~와 비슷한" 기준 프로젝트 | `target.similarToProjectId` | PROJECT |
| 사람 이름 | `target.employeeName` (연결 안 함, BE가 구성원 ID로 바꿈) | - |
| 투입 가능 시점 ("5월", "다음 달") | `filters.availability {from, to}` | - |
| 수행 시기 ("작년", "2022년") | `filters.period {from, to}` | - |
| 끝난 프로젝트 | `filters.projectStatus: "ended"` | - |
| "N년 차 이상" | `filters.minCareerYears` + `careerScope: "total"` | - |
| "상위 N명" | `limit` (없으면 20) | - |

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

## 보정 규칙 (코드)

LLM이 자주 틀리는 곳을 코드로 고칩니다. 평가셋 문장은 프롬프트에 넣지 않았습니다 (프롬프트 예시는 지어낸 이름).

| 규칙 | 예 |
|---|---|
| 일반 표현은 해당 표준 항목 전부 (도메인) | 금융 → D07·D08, 제조 → D02·D04·D05 |
| 질문에서 앞뒤 글자가 더 맞는 항목이 있으면 그것만 | "1금융권" → D07, "제조 대외" → D05 |
| 표기 바로 뒤에 "스킬셋"이 오면 스킬셋 칸, "직무"가 오면 직무 칸 | "금융 스킬셋" → SS20 (도메인 아님) |
| 연결 못 한 표기는 다른 칸으로 한 번 더 (확신 0.9 이상만) | "○○ 프로젝트" → 고객사, 스킬셋을 기술로 뽑은 것 → 스킬셋 |
| 끝의 "프로젝트"는 떼고 연결 (표준 프로젝트 이름은 "프로젝트"로 끝나지 않음) | |
| 연결된 프로젝트 이름 속 고객사는 조건에서 뺌 | "[가나물산] 물류 구축" → 프로젝트만 |
| "비슷"이 있는데 기준 프로젝트를 조건 칸에 넣었으면 target으로 | |
| `employee_search`인데 고객사·기준 프로젝트 조건이 있으면 `similar_experience` | "가나물산에서 자바 써본 사람" |

## 이어지는 질문, 되묻기 답

- `pending`이 있으면 (되물은 뒤 답) 그 `filters`·`target`·`intent`에 이번 답의 조건을 더합니다.
- 없으면 `history`의 마지막 assistant 턴 `query`에 더합니다 ("그중에 자바 되는 사람만").
- LLM에는 이전 대화 6턴과 이전 조건 칸 이름을 주고, **새로 더해진 조건만** 받습니다. intent는 이번 질문의 값을 쓰고, 없으면 이전 값을 씁니다.

## 방식 비교 (개발용 평가셋, LLM gpt-4o-mini · Jev jev-1.13.0)

| 방식 | 응답 type 정답 (150) | 전체 완전 일치 (150) | query 완전 일치 (126) | 틀린 ID 확정 |
|---|---|---|---|---|
| LLM 해석 + 연결 Jev (분기 없음) | - | - | 89.7% | 0 |
| Jev가 분기·intent·작은 목록(도메인·직무·스킬셋·역할) 항목별 y/n + 큰 목록만 LLM | 97.3% | 59.3% | 53.2% | 49 |
| **Jev 분기 + LLM 해석 + 연결 Jev (지금)** | **96.7%** | **88.0%** | 86.5% | **0** |

- Jev는 질문 전체를 보고 하나를 고르는 분기는 잘합니다 (범위 밖 12/12, 되묻기 11/12).
- 작은 목록을 항목마다 "질문에 있나?"로 물으면 Jev가 넓게 YES를 줍니다 ("아키텍트" → 직무 4~6개, 직무 정밀도 31%). 역할은 대부분 놓칩니다 (재현율 17%). 고객사를 보고 질문에 없는 도메인을 추론하기도 합니다. 그래서 조건은 LLM이 표기를 뽑고 연결 Jev가 고르는 방식을 유지합니다.
- query 완전 일치가 89.7% → 86.5%로 낮아진 것은 분기가 검색 질문 4개를 되묻기로 보낸 탓입니다 (아래 약점). 연결 정확도는 같습니다.

### LLM 없이 조건 뽑기 실험

검색 질문 126개, 칸 6개(기술·고객사·도메인·직무·스킬셋·역할)가 모두 맞은 질문 수입니다. 프로젝트·intent·기간은 넣지 않았습니다.

| 방식 | Jev에게 묻는 것 | 6칸 모두 맞음 |
|---|---|---|
| 지금 (LLM 표기 추출 → 연결 Jev) | 표기 하나 → 표준 ID | **112** |
| ① 표준 항목을 선택지로 | 유형마다 "질문에 나오는 ○○는?" (선택지: 표준 목록 + 없음) | 정밀도 48~76% |
| ② 조각마다 종류 | 질문 조각(1~3단어)마다 "무엇의 이름인가?" | 80 |
| ③ 질문 조각을 선택지로 | 종류마다 "○○에 해당하는 조각은?" (선택지: 조각 + 없음, 두 번째도 한 번 더) | 83 |
| ③ 보완 (`eval/jev_only.py`) | ③ + 사람 이름 칸, "○○ 스킬셋·직무" 규칙, 연결 실패 시 다른 종류로 | 89 |

- 문장 전체를 보고 표준 항목을 고르게 하면(①) Jev가 질문에 없는 것을 추론합니다 ("전력공사" → 도메인 공공, "SK텔링크" → 통신).
- 질문 조각을 선택지로 주면(③) 추론이 사라지고 이름 경계도 잘 잡습니다. 기술(정밀도 100%, 재현율 90%)과 도메인(97%, 91%)은 지금 방식과 거의 같습니다.
- 남은 차이는 종류 판단입니다: 역할·직무·스킬셋 혼동 ("DevOps 엔지니어" → 직무), 표기 변형 고객사 ("철시공" → 도메인), 프로젝트 칸이 없어 프로젝트 이름 속 고객사가 조건에 들어감. LLM 없는 질의 해석은 별도 이슈에서 ③ 보완판부터 이어 갑니다.

## 개발용 평가셋 점수 (지금 방식)

| 지표 | 값 |
|---|---|
| 응답 type 정답 | 96.7% (query 122/126, clarify 11/12, notice 12/12) |
| clarify about · pending 일치 | 91.7% · 91.7% |
| notice reason 정답 | 100% |
| query intent 정답 · 완전 일치 | 96.0% · 86.5% |
| 확정한 연결 중 틀린 ID | **0 / 125** |
| 확정 못 함 (unresolved, 조건에서 빠짐) | 15 |
| LLM 호출 | 136 / 150 (범위 밖 12개 등은 LLM 없이 끝) |

| 칸 | 일치 | ID 정밀도 | ID 재현율 |
|---|---|---|---|
| skillIds | 91.9% | 100% | 92.3% |
| roleIds · jobIds · skillsetIds | 100% | 100% | 100% |
| domainIds | 92.3% | 100% | 94.3% |
| clientIds | 72.2% | 100% | 72.2% |
| projectIds | 75.0% | 100% | 75.0% |
| availability · projectStatus · similarToProjectId | 100% | | |
| employeeName | 92.9% | | |

남은 틀림은 대부분 **조건이 빠진 것**이고, 틀린 ID로 거른 것은 없습니다.

- 분기: "○○ 스킬셋 중에", "Middleware, Database Engineering 중" 처럼 "중"이 들어간 검색 질문 4개를 대상 되묻기로 보냄. "기술 하나 + 잘할 수 있는 사람"을 검색으로 봄 (정답은 목적 되묻기).

- 표기 변형을 연결하지 못함: EugTech(유진테크), KTele, 유라코퍼, 전력공사, 철시공, Chai, TMS 10. 모두 unresolved로 남고, 일부는 suggestions에 정답 후보가 있습니다.
- 고객사와 도메인이 붙은 표현에서 경계를 못 나눔: "성우하이텍 대전사업장 텔레콤 프로젝트"
- 이름 끝 글자를 조사로 자름: "민호도" → "민호"

시험용(`--set test`)은 아직 돌리지 않았습니다. 마지막에 한 번만 돌립니다.

## 다음 단계

- `unresolved`가 있을 때 되물을지, 조건 없이 검색할지 결정 (지금은 조건 없이)
- 답변 작성 (`answer`): 검색 결과를 받아 순위·근거·답변 문장
