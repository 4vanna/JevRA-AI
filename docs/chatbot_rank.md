# 챗봇 후보 랭킹 (Jev ④)

BE가 챗봇 `query`로 DB를 조회한 사람 목록을 보내면, AI가 질문 조건에 얼마나 맞는지 판정해 순서를 다시 정하고 후보마다 추천 이유와 미충족 조건을 붙입니다. AI는 DB를 직접 조회하지 않습니다. 이유·미충족 조건은 규칙으로 만들고 LLM은 쓰지 않습니다.

서버: `POST /api/v1/chat/rank` ([main.py](../main.py)), 코드 `src/chatbot/rank.py`. 응답은 항상 200 (요청 모양이 틀리면 400 `INVALID_INPUT`). AI 서버에서 예상 못한 오류가 나도 BE 순서 그대로 돌려줍니다 (`method: fallback`). 요청·응답 칸 이름은 camelCase입니다.

## 언제 부르나 (BE가 판단)

- `query.intent`가 `employee_search` · `available_staff` · `short_term_support` · `similar_experience` 중 하나
- 조회 결과가 2명 이상

다른 목적(`growth_check` 상세, `skill_distribution` · `project_review` 집계)이나 0~1명이면 부르지 않습니다. 잘못 불러도 오류 없이 BE 순서 그대로 돌려줍니다.

## 요청

```json
{"question": "SK 프로젝트에서 Java 써 본 사람 3월에 투입 가능해?",
 "askedAt": "2026-11-30",
 "query": {"intent": "available_staff",
           "filters": {"skillIds": ["S001"], "clientIds": ["C01"], "availability": {"from": "2027-03", "to": "2027-03"}},
           "target": {}, "limit": 20},
 "candidates": [
   {"employeeId": "E0012", "careerYears": 9, "availableFrom": "2027-02",
    "jobIds": ["J05"], "skillsetIds": ["SS10"], "memberSkillIds": ["MS132"],
    "projects": [{"projectId": "P0001", "roleIds": ["R05"], "skillIds": ["S001", "S161"], "start": "2024-01", "end": "2024-12"}]}
 ]}
```

| 칸 | 뜻 |
|---|---|
| `question` · `askedAt` | 챗봇에 보낸 질문과 날짜 그대로 |
| `query` | 챗봇이 돌려준 `query` 그대로 (intent · filters · target · limit) |
| `candidates[]` | 조회 결과 순서 그대로 (이 순서가 동점·실패 때 기준) |

**후보 근거 (모두 표준 ID, BE에 저장된 값 그대로)**

| 칸 | 뜻 | 없으면 |
|---|---|---|
| `employeeId` | 구성원 ID | **필수** (없으면 그 후보는 판정 없이 맨 뒤) |
| `careerYears` | 총 경력 연수 | `null` |
| `availableFrom` | 투입 가능 시작 월 `YYYY-MM` | `null` (= 확인 필요) |
| `jobIds` · `skillsetIds` · `memberSkillIds` | 직무 · 스킬셋 · 보유기술 (직무는 여러 개일 수 있음. 옛 `jobId` 하나도 받음) | `[]` |
| `projects[]` | 수행 이력. `projectId`, `roleIds`, `skillIds`, `start`, `end` (`YYYY-MM`, 본인 참여 기간) | `[]` |

고객사·도메인은 보내지 않습니다. AI가 `projectId`로 표준 목록(`project_client`, `project_domain`)에서 찾습니다.

## 응답

```json
{"ranked": [
   {"employeeId": "E0012", "fitScore": 0.93, "fitLabel": "GOOD",
    "reasons": [{"field": "skillIds", "standardId": "S001", "name": "Java", "projectIds": ["P0001"]},
                {"field": "clientIds", "standardId": "C01", "name": "SK", "projectIds": ["P0001"]},
                {"field": "availability", "value": "2027-02"}],
    "unmet": []}
 ],
 "method": "jev"}
```

| 칸 | 뜻 |
|---|---|
| `ranked[]` | 다시 정한 순서. 받은 후보를 하나도 빼지 않음 |
| `fitScore` | 0~1. `P(GOOD) + 0.5 × P(PARTIAL)`. Jev로 판정하지 않은 후보는 `null` |
| `fitLabel` | `GOOD` 조건을 모두 충족하고 직접 경험 / `PARTIAL` 일부 충족 / `POOR` 핵심 조건 미충족. 판정 안 했으면 `null` |
| `reasons[]` | 충족한 조건. 근거가 된 프로젝트는 `projectIds` |
| `unmet[]` | 못 맞춘 조건. 근거 자료가 없어 모르는 것은 `"reason": "NO_DATA"` (예: `availableFrom` 없음) |
| `method` | `jev` Jev 판정 순 / `rule` 규칙 순 (역량 조건이 없는 질문) / `fallback` BE 순서 그대로 (호출 실패·목적이 대상 아님) |

`reasons`와 `unmet`은 `method`와 상관없이 항상 채웁니다 (규칙이라 호출 실패와 무관).

## 정렬

| 경우 | 순서 |
|---|---|
| 역량 조건(기술 · 보유기술 · 역할 · 직무 · 스킬셋 · 도메인 · 고객사 · 프로젝트 · 비슷한 프로젝트)이 있음 | Jev 판정 `fitScore` 높은 순, 같으면 BE 순서 (`jev`) |
| 역량 조건이 없음 (예: "3월에 투입 가능한 사람") | Jev 안 부름. 미충족 조건 적은 순 → 투입 가능 시작이 이른 순 (없으면 뒤) → 경력 많은 순 → BE 순서 (`rule`) |
| Jev 호출 실패 (재시도 2회 → 대체 모델도 실패) | BE 순서 그대로 (`fallback`) |
| 31번째 후보부터 (`jev`일 때만, 규칙 정렬은 전원) · `employeeId` 없는 후보 | 판정 없이 뒤에 BE 순서로 붙임 |
| 목적이 대상 4개가 아님 | BE 순서 그대로 (`fallback`) |

## 조건별 충족 판단 (규칙)

수행 시기(`period`)와 끝난 프로젝트(`projectStatus: "ended"`)는 따로 따지지 않고 **프로젝트를 거르는 데** 씁니다: 그 기간에 겹치는(끝난) 프로젝트만 근거로 봅니다.

| 조건 | 충족 |
|---|---|
| `skillIds` | 근거 프로젝트 `skillIds`에 있음 |
| `memberSkillIds` | `memberSkillIds`에 있음 |
| `roleIds` | 근거 프로젝트 `roleIds`에 있음 |
| `jobIds` | `jobIds`에 있음 |
| `skillsetIds` | `skillsetIds`에 있음 |
| `clientIds` · `projectIds` | 근거 프로젝트의 고객사 · ID가 같음 (SK이노베이션은 SK가 아님: 표준 ID로만 비교) |
| `domainIds` | 근거 프로젝트의 도메인 중 **하나라도** 같음 (일반 표현이 여러 표준으로 풀림: "금융" → D07·D08) |
| `target.similarToProjectId` | 그 프로젝트를 함 (`basis: same`) → 고객사가 같은 프로젝트 (`client`) → 도메인이 같은 프로젝트 (`domain`) 순으로 찾음 |
| `minCareerYears` | `careerYears` 이상 (없으면 `NO_DATA`) |
| `availability` | `availableFrom`이 `availability.to` 이하 (없으면 `NO_DATA`) |

같은 기술의 `skillIds`와 `memberSkillIds`(챗봇이 같은 이름으로 함께 채움)는 기술 조건 하나로 셉니다. 프로젝트에서 썼거나 보유기술에 있으면 충족입니다.

**reasons · unmet 한 줄의 모양**

```json
{"field": "skillIds", "standardId": "S001", "name": "Java", "projectIds": ["P0001"], "memberSkillIds": ["MS132"]}
{"field": "similarToProjectId", "standardId": "P0001", "name": "SK 개발자 통합 플랫폼 구축", "projectIds": ["P0107"], "basis": "client"}
{"field": "clientIds", "standardId": "C01", "name": "SK"}
{"field": "minCareerYears", "value": 9}
{"field": "availability", "value": "2027-02"}
{"field": "availability", "reason": "NO_DATA"}
```

- 표준 항목 조건: `standardId`와 `name`. reasons에는 근거(`projectIds` 근거 프로젝트, `memberSkillIds` 보유기술)도 들어 있습니다.
- 경력·투입 가능: `value`에 후보의 값이 들어 있습니다. 자료가 없으면 `reason: NO_DATA`이고, 경력이면 `value`에 조건 값을 넣습니다.

투입 비율(%)은 BE에 칸이 생기면 `availability`를 주별 비율로 바꿉니다 (지금은 시작 월만).

## 평가 (`eval/rank.py`)

```bash
python eval/rank.py --set dev                  # 일부만 맞는 사람이 섞인 30명 (질문별 줄 포함)
python eval/rank.py --set dev --good-only      # 조건을 모두 충족한 사람끼리 (BE가 AND로 거른 경우)
python eval/rank.py --set val --summary        # 검증용은 합계만
```

가짜 DB는 개발용 가상 프로필 200건과 정규화 정답지(표준 ID)로 만듭니다. 질문 세트의 정답 query로 후보를 뽑고, BE 순서는 무작위로 둡니다. 정답 등급은 규칙으로 정합니다: GOOD(조건을 모두 충족하고 기술은 프로젝트에서 직접 씀), PARTIAL(일부 충족), POOR. 정답 등급이 규칙이라 '미충족 수 순 규칙'이 상한에 가깝습니다.

| 2026-11-30 (jev-1.13.0, 프로젝트 8개) | 개발용 | 개발용2 | 검증용 (합계만) |
|---|---|---|---|
| 상위 10명 중 GOOD: Jev / 규칙 / BE 순서 | 97.1% / 87.8% / 29.5% | 99.0% / 92.8% / 32.3% | 93.5% / 94.2% / 41.2% |
| nDCG@10 Jev / 규칙 / BE 순서 | 0.977 / 0.954 / 0.705 | 0.979 / 0.977 / 0.704 | 0.975 / 0.971 / 0.701 |
| 모두 충족한 사람끼리 nDCG@10 (근거 프로젝트 수 기준) Jev / BE 순서 | 0.752 / 0.612 | 0.772 / 0.668 | - |
| Jev 등급 = 정답 등급 | 56.8% | 55.9% | 54.8% |

- 적합도 0.8 이상은 모두 정답 GOOD, 0.6~0.8은 87~88% GOOD (개발용·개발용2). 등급 일치가 낮은 건 Jev가 정답 GOOD을 PARTIAL로, 투입 시점만 맞는 정답 PARTIAL을 POOR로 보기 때문. `fitLabel`을 점수 구간으로 정하는 건 검증용을 본 뒤라 새 데이터로 확인할 때까지 바꾸지 않음.
- 요청 크기: 보통 약 4만 자. 프로젝트가 가장 많은 30명이면 45,128자 = 입력 27,256 토큰 (한도 약 64k), 요청 1번 약 $0.001.
- 프로젝트 8 → 15개: 개발용 상위 10명 +1.0%p, 개발용2 −3.8%p, 모두 충족한 사람끼리 −0.008 / +0.003, 토큰 약 1.5배 (41,981) → 8개 유지.
- 모두 충족한 사람끼리: Jev가 무작위보다 낫지만 차이가 작음 (적합도가 0.68~0.94로 퍼지긴 함). 조건에 맞는 프로젝트가 16개인 사람과 1개인 사람이 섞인 질문에서 약함 (8개까지만 보여서). 근거에 "조건에 맞는 프로젝트 N개" 한 줄 추가: 모두 충족 +0.010 / −0.007, 섞인 목록 −0.7 / −0.8%p, 등급 일치 −8%p → 버림. 판정 기준에 "많고 최근일수록 더 잘 맞음" 문장도 함께 넣어 봤지만 비슷하거나 나빠서 버림.

## 남은 것

| 일 | 필요한 것 |
|---|---|
| 조건을 모두 충족한 사람끼리의 순서 기준 (최근 경험 우선인지, 경험 횟수 우선인지) | 팀 결정. 정해지면 그 기준으로 평가하고 근거 글·판정 기준을 손봄 |
| `fitLabel`을 적합도 구간으로 (예: 0.6 이상 GOOD) | 새 데이터(5번째 시험용 등)로 확인 |
| 보유기술 숙련도(상·중·하) | BE가 `memberSkills: [{memberSkillId, proficiency}]`로 보내기로 합의 |
| 주별 투입 가능 비율 (완전 · 일부 · 확인 필요) | BE에 투입 비율(%) 칸 |
| BE가 실제로 가진 칸 확인 | `careerYears`, `availableFrom`, 프로젝트별 `roleIds`·`skillIds` |
