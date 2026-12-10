# 챗봇 질문 평가셋

> 생성기(`generator/`)는 2026-12-04에 삭제했습니다. 아래 생성 방법은 기록용이고, 만든 질문 세트(`data/questions/`)는 그대로 씁니다.

챗봇이 **질문을 제대로 이해했는지**를 채점하는 평가셋입니다. 정답은 AI가 BE에 돌려줄 응답(자연어 질의 JSON 수정안 v2의 `query` / `clarify` / `notice`) 그대로입니다. 최종 답변(`answer`)의 정답은 계산 규칙(투입 가능, 교육 시급 등)이 정해진 뒤 추가합니다.

```bash
python -m generator.questions                 # 개발용 150개 → data/questions/dev.jsonl
python -m generator.questions --make-templates test  # 시험용 뼈대 → generator/test_templates.yml (챗봇 개발자가 아닌 사람이 검토)
python -m generator.questions --set test      # 시험용 150개 → data/questions/test.jsonl (챗봇을 고칠 때 열지 않음)
python -m generator.questions --make-templates val   # 검증용 문장 뼈대를 LLM으로 새로 → generator/val_templates.yml (검토 후)
python -m generator.questions --make-templates dev2  # 개발용2 뼈대 → generator/dev2_templates.yml (검토 후)
python -m generator.questions --set dev2      # 개발용2 150개 → data/questions/dev2.jsonl (고칠 때 봄)
python -m generator.questions --set val       # 검증용 150개 → data/questions/val.jsonl (방식 비교용, 합계만 봄)
python -m generator.questions --make-templates dev3  # 개발용3 뼈대 → generator/dev3_templates.yml (검토 후)
python -m generator.questions --set dev3      # 개발용3 155개 → data/questions/dev3.jsonl (고칠 때 봄)
python -m generator.questions --no-llm        # LLM 말투 변형 없이 틀 문장 그대로
```

## 만드는 방법

1. **질문 틀**: 시나리오 8개, 일반 조건 검색, 되묻기 답, 이어지는 질문, 모호한 질문, 범위 밖 질문의 틀을 코드에 둡니다 (`generator/questions.py`).
2. **슬롯 채우기**: 틀의 `{client}` `{skill}` `{role}` 등에 standard.yml 항목을 넣습니다. 표기는 프로필 생성기의 변형 규칙을 그대로 써서 `SKT`, `자바`, `피엠` 같은 표기가 섞입니다. 채팅에 어울리지 않는 프로젝트 표기(사업 코드, 꼬리말, 연도가 두 번)는 뺍니다. 고객사는 채팅에서 실제로 쓰는 형태만 씁니다: 원래 이름, 띄어쓰기 변형, 공식 약어(KORAIL, LH), 법인 표기, 한글·영문 표기 바꿈, 사람이 고른 한글 줄임말(건보공단, 심평원, 한전 등 `CHAT_CLIENT_SEEDS`). 정규화 시험용으로 비튼 변형("NvrCorp", "경기Gov", "철시공")과 사업장·부서 꼬리말, 괄호 표기는 쓰지 않습니다 (2026-11-25부터, 모든 세트). 프로젝트를 바꿔 쓴 표기는 그 낱말이 모두 들어 있는 표준 프로젝트가 정답 하나뿐일 때만 씁니다 (연도를 뺀 "NEW ITO 사업 1차"는 2011년판·2016년판에 똑같이 맞아 정답을 정할 수 없음, 표준 이름 그대로는 허용, 2026-11-26부터).
3. **정답**: 코드가 수정안 v2 모양으로 기록합니다. 기술은 같은 이름의 보유기술 ID(MS…)도 같이 넣습니다 (Spring Framework S070 → Spring MS127).
4. **LLM 말투 변형**: 같은 뜻을 다른 말투로만 바꿉니다. 연결 표기와 기간 표현("5월", "다음 달", "5년 차")이 그대로 남았는지 검사하고, 빠지면 틀 문장을 씁니다.
4-1. **말투 변형 검사**: LLM이 말투를 바꾼 문장에서 정답 조건이 되는 말(끝난·종료, 비슷, N명, 다음 달, N년 차 이상, 직무, 스킬셋)이 빠지거나 새로 생기면 틀 문장을 그대로 씁니다 ("끝난"이 빠져 정답의 `projectStatus`만 남던 문제, 2026-11-26부터).
5. **사람 이름**: 가상 프로필 ID에 가짜 이름을 붙입니다 (`data/questions/names_<set>.yml`, 개발용 V001~, 시험용 T001~ 따로). 실제 사람이 아닙니다.

검증용은 시험용을 두 번 쓴 뒤(JEV-105) 방식을 비교하려고 만들었습니다. 개발용 틀과 다르게, 조건 명세(시나리오·빈칸·뜻)는 코드가 정하고 문장 뼈대는 LLM이 새로 씁니다 (개발용 틀은 보여 주지 않음, `python -m generator.questions --make-templates val` → `generator/val_templates.yml`). 코드 검사(빈칸·뜻 낱말·조사·시점 두 개·다른 칸 표시·범위 밖 낱말)를 통과한 것 중 사람이 뜻이 다른 문장을 지웠습니다. 기술·고객사·프로젝트·역할은 개발용에 나온 항목을 빼고 채우고, 교육·채용 시나리오는 지금 범위 밖이라 뺍니다. 개발용과 같은 틀·질문은 0개입니다. 개발용2도 같은 방식으로 만들되 검증용과 같은 문장은 버리고, 검증용에 나온 기술·고객사·프로젝트·역할은 빼고 채웁니다 (검증용 이름을 외우지 않게). 개발용2와 개발용·검증용 사이 같은 틀·질문도 0개입니다. 개발용3(2026-12-01, seed 20261202·이름 seed 55)은 챗봇 앞단을 LLM으로 바꿀 때 검증용을 한 번 본 뒤 새로 만든 개발용입니다. 개발용2와 같은 방식이고 개발용·개발용2·검증용 항목은 빼고 채웠습니다. 뼈대 검토는 챗봇 개발자가 했고(개발용이라), 뜻이 다른 11줄을 지웠습니다. 끝난 프로젝트 점검 문장은 생성 검사를 통과하지 못해 없습니다. 다섯 번째 시험용에서 목적이 바뀌는 이어지는 질문이 약점으로 나와, 시험용에만 있던 이 유형 6개를 개발용3에 넣어 155개로 다시 만들었습니다 (12-01). 다음 시험용은 개발용3 항목도 빼고 채웁니다. 시험용(2026-11-25 새로 만듦, 150개)도 같은 방식으로 뼈대를 LLM이 새로 쓰고, 개발용·개발용2·검증용과 같은 문장은 버리며, 이 세 세트에 나온 기술·고객사·프로젝트는 빼고 채웁니다 (역할처럼 빼면 5개도 안 남는 칸은 그대로). 시험용 가상 프로필(T001~)을 씁니다. 뼈대 검토(뜻이 다른 문장 줄 지우기)는 챗봇 개발자가 아닌 사람이 해서, 개발자가 시험용 문장을 보지 않게 합니다. 예전 시험용(70개, 옛 틀·정규화 시험용 고객사 변형)은 두 번 써서 폐기했고, 11-25판은 한 번 써서 2026-11-26에 새 뼈대(seed 20261130, 예전 시험용 뼈대와 같은 문장도 버림)로 교체했습니다. 개발용과 시험용은 seed와 이름 표가 다릅니다. 같은 seed로 다시 돌리면 같은 틀 문장이 나옵니다 (LLM 답은 캐시 `out/cache/generate`).

## 분기와 응답 type (gold.branch → gold.type)

| 분기 | 뜻 | 응답 type | 예시 |
|---|---|---|---|
| `CLEAR` | 조건이 표준 항목만으로 바로 정해짐 | `query` | 우리 회사 통신 쪽 기술 구성이 어떻게 돼? |
| `INTERPRET` | 상대 기간, "비슷한" 같은 계산·해석이 필요 | `query` | 5월에 투입 가능한 PM 있어? |
| `AMBIGUOUS` | 목적이나 대상이 없어 되물어야 함 | `clarify` | 자바 잘하는 사람 있어? |
| `OUT_OF_SCOPE` | 서비스 범위 밖 | `notice` (`OUT_OF_SCOPE`) | 연봉 얼마야? |

## 시나리오 (scenario → query.intent)

| scenario | intent | 사용자 · 상황 |
|---|---|---|
| `HR_A_DIST` | `skill_distribution` | HR · 전사 역량 분포 |
| `HR_B_TRAINING` | 없음 → `notice` `OUT_OF_SCOPE` | HR · 교육 대상 (MVP에서 빠짐, 2026-11-26부터 평가셋에서 뺌) |
| `HR_B_HIRING` | 없음 → `notice` `OUT_OF_SCOPE` | HR · 채용 필요 기술 (MVP에서 빠짐, 2026-11-26부터 평가셋에서 뺌) |
| `LEAD_A_SUPPORT` | `short_term_support` | 팀장 · 단기 지원 |
| `LEAD_B_REVIEW` | `project_review` | 팀장 · 종료 프로젝트 활용도 점검 |
| `LEAD_C_GROWTH` | `growth_check` | 팀장 · 경력 정체 확인 |
| `PM_A_AVAILABLE` | `available_staff` | 영업·PM · 신규 가용 인력 |
| `PM_B_SIMILAR` | `similar_experience` | 영업·PM · 유사 경험자 |
| `GEN_SEARCH` | `employee_search` | 공통 · 조건으로 사람 찾기 |

모호한 질문과 범위 밖 질문은 `null`입니다.

## 묶음 (tags)

| 값 | 내용 | 개발용 / 시험용 |
|---|---|---|
| (없음) | 시나리오 기본 질문. 시나리오 8개 각각 같은 개수 | 96 / 48 |
| `multi` | 조건이 3~4개인 질문 | 기본 질문 안에 포함 |
| `generic` | 표준값이 아니라 여러 ID로 풀리는 일반 표현 ("금융" → D07·D08, "제조" → D02·D04·D05, "개발자" → J05) | 8 / 4 |
| `pending` | 되물은 뒤 사용자 답. `pending`에 되물을 때 확정한 조건이 실려 오고, 정답은 그 조건 + 답의 조건 | 10 / 5 |
| `follow` | 이어지는 질문 ("그중에 …만"). 앞 assistant 턴에 그때 쓴 `query`가 실려 오고, 정답은 그 조건 + 새 조건 | 12 / 6 |
| `switch` | 이어지는 질문인데 목적이 바뀜 ("그 사람들 기술 분포는?", "그중에 ○○랑 비슷한 일 해본 사람으로"). 정답은 앞 조건 + 새 조건, intent는 바뀐 목적 (시험용만) | 0 / 6 |
| `borderline` | 인사·인력 이야기라 범위 안처럼 보이지만 범위 밖 (연봉, 인사평가, 병가, 개인 연락처, 다른 회사 사람) | 범위 밖의 절반 |

모호한 질문은 개발용 12 / 시험용 4, 범위 밖은 12 / 4개입니다.

## 한 줄 형식

요청 부분(`question`, `history`, `pending`, `asked_at`)은 수정안 v2의 ④ BE → AI 요청과 같은 모양이고, `gold`가 AI가 돌려줘야 할 응답입니다.

```json
{"id": "QD010", "role": "영업·PM", "scenario": "PM_A_AVAILABLE", "tags": ["follow"],
 "question": "그 중에서 UX 디자이너 해본 사람들만 알려줘.", "template": "그중에 UX 디자이너 해본 사람만", "llm": true,
 "asked_at": "2026-11-25",
 "history": [{"role": "user", "text": "5월에 투입 가능한 PM 있어?"},
             {"role": "assistant", "text": "조건에 맞는 사람을 찾았어요.",
              "query": {"intent": "available_staff", "filters": {"roleIds": ["R01"], "availability": {"from": "2027-05", "to": "2027-05"}}, "target": {}}}],
 "pending": null,
 "gold": {"branch": "CLEAR", "type": "query",
          "query": {"intent": "available_staff",
                    "filters": {"roleIds": ["R01", "R12"], "availability": {"from": "2027-05", "to": "2027-05"}},
                    "target": {}, "limit": 20},
          "tools": ["search_people", "evaluate_candidates", "get_career_evidence"],
          "clarify": null, "notice": null,
          "resolved": [{"text": "UX 디자이너", "field": "roleIds", "standardIds": ["R12"]}]}}
```

| 필드 | 뜻 |
|---|---|
| `question` | 챗봇에 넣을 질문 (LLM이 바꾼 문장, 실패하면 `template`과 같음) |
| `template` | 틀에 값을 채운 원래 문장 |
| `asked_at` | 질문 시각. 상대 기간("다음 달", "5월")은 이 날짜 기준으로 정답에 풉니다 |
| `history` | 최근 대화 `[{role, text, query?}]`. assistant 턴의 `query`는 그 턴에 쓴 조건 |
| `pending` | 직전에 되물은 내용 `{intent, filters, target, clarify, clarifyCount}` (수정안 v2 ②의 pending) |
| `gold.query` | `{intent, filters, target, limit}`. `filters`·`target`은 값이 있는 칸만. 칸 이름은 수정안 v2 ① 그대로 (`skillIds` `memberSkillIds` `roleIds` `domainIds` `clientIds` `projectIds` `jobIds` `skillsetIds` `minCareerYears` `careerScope` `period` `availability` `projectStatus` / `employeeName` `similarToProjectId`) |
| `gold.tools` | 분기 정답: 이 질문에 실행할 도구 순서 (흐름 v5.1 목적 → 분기 → 도구 순서, `agent.ORDER`). 되묻기·안내는 `[]`. 2026-12-10 정답 `query`에서 만들어 넣음 (#187) |
| `gold.clarify` | `{about, pending}`. `about`: `purpose`(목적) / `target`(대상). `pending`: 되물을 때 이미 확정한 조건 |
| `gold.notice` | `{reason}` |
| `gold.resolved` | 질문 속 표기 → 표준 ID `[{text, field, standardIds}]`. 사람은 `field: employeeName`, `standardIds: []`, 가짜 DB 테스트용 `testMemberId` |

## 다루지 않는 것 (팀 결정)

- **권한**: BE가 DB 조회 단계에서 처리합니다 (HR 전사, 팀장 우리 팀원, 영업·PM 전사). AI는 권한이 이미 걸린 결과만 받는다고 보고, 평가셋에도 권한 필드가 없습니다. 범위 밖 조회로 결과가 없으면 챗봇은 `notice`(`NOT_FOUND`)로 답합니다.
- **이름 → 구성원 ID**: BE가 DB에서 바꿉니다. AI는 질문에서 이름만 뽑아 `target.employeeName`으로 넘깁니다 ("그 사람"이면 대화 이력에서 가져옴).
- **동명이인**: 이번 프로젝트에서 다루지 않습니다. 가짜 이름은 세트 안에서 모두 다릅니다.
- **최종 답변의 정답**: 계산 규칙(투입 가능, 교육 시급 등)이 정해진 뒤 추가합니다.

## 네 번째 시험용 (2026-11-26, JEV-118 고도화를 마친 뒤 최종 확인용)

세 번째 시험용은 JEV-118 시작점 채점에 한 번 써서 새로 만듭니다 (seed 20261201, 이름 seed 77). 실제 사용에 더 가깝게 두 가지를 더했습니다. 둘 다 개발용·개발용2·검증용에는 없는 유형이라 점수가 낮게 나올 수 있습니다.

- **한글 기술명**: 기술 빈칸의 30%를 한글 표기(자바스크립트, 리눅스, 스프링부트 …)로 채웁니다 (`KO_SKILL`). 한글 표기가 있는 기술은 530개 중 30개입니다 (프로필 생성기 변형 규칙 SK-LANG 등).
- **목적이 바뀌는 이어지는 질문** (`switch`): 위 표. 챗봇은 앞 목적을 유지하고 Jev가 확신 0.8 이상으로 다른 목적을 고를 때만 바꾸는데, 이 기준을 재려고 넣었습니다.

뼈대는 이전과 같이 LLM이 새로 쓰고 (세 번째 시험용·개발용·개발용2·검증용과 같은 문장 0개), 챗봇 개발자가 아닌 사람이 검토한 뒤 평가셋을 만들어 한 번만 채점합니다.
