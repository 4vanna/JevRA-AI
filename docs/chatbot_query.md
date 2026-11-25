# 챗봇 질의(query) 만들기

사용자 질문을 BE가 검색할 수 있는 조건 JSON(자연어 질의 JSON 수정안 v2의 ① `query`)으로 바꿉니다. 분기 판단(`clarify`·`notice`)은 다음 단계에서 붙입니다.

```python
import sys; sys.path.insert(0, "src/chatbot")
from query import build_query
build_query({"question": "5월에 투입 가능한 자바 개발자 있어?", "askedAt": "2026-11-25", "history": [], "pending": None})
```

```bash
python eval/questions.py              # 개발용 평가셋 채점 (정답 type이 query인 126개)
python eval/questions.py --limit 10   # 앞 10개만
python -m unittest tests/test_chatbot_query.py
```

LLM 설정은 `.env`의 `CHATBOT_LLM_API_KEY` / `CHATBOT_LLM_MODEL` / `CHATBOT_LLM_URL`(OpenAI 호환)입니다. 비우면 `GENERATOR_LLM_*` 묶음을 씁니다. 같은 요청의 답은 `out/cache/chatbot`에 저장합니다.

## 흐름

```
질문 ─▶ ① 질문 해석 (LLM) ─▶ ② 표준 항목 연결 (정규화 + Jev) ─▶ ③ 기간·합치기 (코드) ─▶ query
        intent, 조건 표기 원문     표기 → 표준 ID                   askedAt 기준 기간, 이전 조건 + 새 조건
```

| 단계 | 하는 일 | 코드 |
|---|---|---|
| ① 질문 해석 | LLM이 intent 하나와 조건 표기를 **질문 글자 그대로** 뽑습니다. 표준 ID는 만들지 않습니다. 질문에 없는 표기는 버립니다 (지어낸 조건 방지) | `parse` |
| ② 표준 항목 연결 | 정규화와 같은 전처리 → 호출 전 규칙 → 후보 검색 → Jev 판정 → 자동 확정 기준을 씁니다. 질문 문장이 Jev의 문맥(`사용자 질문`)으로 들어갑니다. 별칭은 읽지도 쓰지도 않습니다 | `link` |
| ③ 기간·합치기 | 상대 기간 풀기, 보유기술 ID 채우기, 이전 조건 합치기 | `build_query` |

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

## 개발용 평가셋 점수 (gpt-4o-mini, 126개)

| 지표 | 값 |
|---|---|
| intent 정답 | 99.2% |
| 완전 일치 (intent + filters + target + limit) | 89.7% |
| 확정한 연결 중 틀린 ID | **0 / 131** |
| 확정 못 함 (unresolved, 조건에서 빠짐) | 17 |

| 칸 | 일치 | ID 정밀도 | ID 재현율 |
|---|---|---|---|
| skillIds | 91.9% | 100% | 92.3% |
| roleIds · jobIds · skillsetIds | 100% | 100% | 100% |
| domainIds | 92.3% | 100% | 94.3% |
| clientIds | 73.7% | 100% | 73.7% |
| projectIds | 75.0% | 100% | 75.0% |
| availability · projectStatus · similarToProjectId | 100% | | |
| employeeName | 92.9% | | |

남은 틀림은 대부분 **조건이 빠진 것**이고, 틀린 ID로 거른 것은 없습니다.

- 표기 변형을 연결하지 못함: EugTech(유진테크), KTele, 유라코퍼, 전력공사, 철시공, Chai, TMS 10. 모두 unresolved로 남고, 일부는 suggestions에 정답 후보가 있습니다.
- 고객사와 도메인이 붙은 표현에서 경계를 못 나눔: "성우하이텍 대전사업장 텔레콤 프로젝트"
- 이름 끝 글자를 조사로 자름: "민호도" → "민호"

시험용(`--set test`)은 아직 돌리지 않았습니다. 마지막에 한 번만 돌립니다.

## 다음 단계

- 분기 판단: 목적이나 대상이 없으면 `clarify`, 범위 밖이면 `notice`
- `unresolved`가 있을 때 되물을지, 조건 없이 검색할지 결정 (지금은 조건 없이)
