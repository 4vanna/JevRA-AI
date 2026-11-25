# 챗봇 질문 평가셋

챗봇이 **질문을 제대로 이해했는지**(분기 판단, 질문 해석, 표준 항목 연결)를 채점하는 평가셋입니다. 최종 답의 정답은 계산 규칙(투입 가능, 교육 시급 등)이 정해진 뒤 추가합니다.

```bash
python generator/questions.py                 # 개발용 150개 → data/questions/dev.jsonl
python generator/questions.py --set test      # 시험용 70개 → data/questions/test.jsonl (챗봇을 고칠 때 열지 않음)
python generator/questions.py --no-llm        # LLM 말투 변형 없이 틀 문장 그대로
```

## 만드는 방법

1. **질문 틀**: 시나리오 7개(HR A·B, 팀장 A·B·C, 영업·PM A·B)와 모호한 질문, 범위 밖 질문, 이어지는 질문의 틀을 코드에 둡니다 (`generator/questions.py`의 `T`, `AMBIGUOUS`, `OUT_OF_SCOPE`, `FOLLOW`).
2. **슬롯 채우기**: 틀의 `{client}` `{skill}` `{role}` 등에 standard.yml 항목을 넣습니다. 표기는 프로필 생성기의 변형 규칙을 그대로 써서 `SKT`, `자바`, `피엠` 같은 표기가 섞입니다. 정답 ID는 코드가 기록합니다.
3. **LLM 말투 변형**: 같은 뜻을 다른 말투로만 바꿉니다. 연결 표기와 기간 표현("5월", "다음 달")이 그대로 남았는지 검사하고, 빠지면 틀 문장을 씁니다.
4. **사람 이름**: 가상 프로필 ID에 가짜 이름을 붙입니다 (`data/questions/names_<set>.yml`, 개발용 V001~, 시험용 T001~ 따로). 실제 사람이 아닙니다.

개발용과 시험용은 seed와 이름 표가 다릅니다. 같은 seed로 다시 돌리면 같은 틀 문장이 나옵니다 (LLM 답은 캐시 `out/cache/generate`).

## 분기 (gold.branch)

| 값 | 뜻 | 예시 |
|---|---|---|
| `CLEAR` | 조건이 표준 항목만으로 바로 정해짐 | 우리 회사 통신 쪽 기술 구성이 어떻게 돼? |
| `INTERPRET` | 상대 기간, "비슷한" 같은 계산·해석이 필요 | 5월에 투입 가능한 PM 있어? |
| `AMBIGUOUS` | 목적이나 대상이 없어 되물어야 함 (`clarify`: `purpose` / `target`) | 자바 잘하는 사람 있어? |
| `OUT_OF_SCOPE` | 서비스 범위 밖 | 연봉 얼마야? |

이어지는 질문("그중에 Java 쓸 줄 아는 사람만")은 `history`에 앞 질문과 조건이 있고, 정답 조건은 앞 조건에 새 조건을 더한 것입니다.

## 묶음 (tags)

| 값 | 내용 | 개발용 / 시험용 |
|---|---|---|
| (없음) | 시나리오 기본 질문. 시나리오 8개 각각 같은 개수 | 96 / 48 |
| `multi` | 조건이 3~4개인 질문 (예: 6월 투입 가능한 프론트엔드 개발자 중 특정 기술 + 특정 고객사 경험) | 기본 질문 안에 포함 |
| `pending` | 되물은 뒤 사용자 답 ("5월 신규 프로젝트 투입용이야"). `pending`에 되물은 질문·조건이 실려 오고, 정답 조건은 둘을 합친 것 | 10 / 5 |
| `follow` | 이어지는 질문 ("그중에 …만") | 14 / 6 |
| `borderline` | 인사·인력 이야기라 범위 안처럼 보이지만 범위 밖 (연봉, 인사평가, 병가, 개인 연락처, 다른 회사 사람) | 범위 밖의 절반 |

모호한 질문은 개발용 14 / 시험용 5, 범위 밖은 16 / 6개입니다. 프로젝트 표기는 채팅에 어울리지 않는 변형(사업 코드, 꼬리말, 연도가 두 번 나오는 것)을 뺍니다.

## 시나리오 (gold.intent)

| 값 | 사용자 | 상황 |
|---|---|---|
| `HR_A_DIST` | HR | 전사 역량 분포 |
| `HR_B_TRAINING` | HR | 교육 대상 |
| `HR_B_HIRING` | HR | 채용 필요 기술 |
| `LEAD_A_SUPPORT` | 팀장 | 단기 지원 가능 팀원 |
| `LEAD_B_REVIEW` | 팀장 | 종료 프로젝트 활용도 점검 |
| `LEAD_C_GROWTH` | 팀장 | 경력 정체 확인 |
| `PM_A_AVAILABLE` | 영업·PM | 신규 가용 인력 |
| `PM_B_SIMILAR` | 영업·PM | 유사 경험자 |

모호한 질문과 범위 밖 질문은 `null`입니다.

## 한 줄 형식

```json
{"id": "QD121", "role": "영업·PM", "scenario": "PM_A_AVAILABLE",
 "question": "5월에 신규 프로젝트 들어갈 수 있는 사람 있나요?", "template": "5월 신규 프로젝트에 투입 가능한 인력 있어?",
 "llm": true, "history": [], "pending": null, "tags": [], "asked_at": "2026-11-25",
 "gold": {"branch": "INTERPRET", "intent": "PM_A_AVAILABLE",
          "conditions": {"period": {"from": "2027-05", "to": "2027-05"}, "available": true},
          "linked": [], "clarify": null}}
```

| 필드 | 뜻 |
|---|---|
| `question` | 챗봇에 넣을 질문 (LLM이 바꾼 문장, 실패하면 `template`과 같음) |
| `template` | 틀에 값을 채운 원래 문장 |
| `asked_at` | 질문 시각. 상대 기간("다음 달")은 이 날짜 기준으로 정답에 풉니다 |
| `history`, `pending` | 이전 대화, 직전에 되물은 내용 `{question, clarify, conditions}` (stateless 요청과 같은 모양) |
| `tags` | 묶음 (위 표) |
| `gold.conditions` | 조건. 표준 ID 목록(`client` `project` `skill` `role` `domain` `job` `skillset`), 사람 이름 `member_name`, `period`, `available`, `ended`, `similar`, `top_n`, `role_history`(해본 역할) |
| `gold.linked` | 질문 속 표기 → 표준 ID (`type`: 표준 섹션 이름 또는 `member`). 사람은 가짜 DB 테스트용 구성원 ID |
| `gold.clarify` | `AMBIGUOUS`일 때 되물을 것 |

## 다루지 않는 것 (팀 결정)

- **권한**: BE가 DB 조회 단계에서 처리합니다 (HR 전사, 팀장 우리 팀원, 영업·PM 전사). AI는 권한이 이미 걸린 결과만 받는다고 보고, 평가셋에도 권한 필드가 없습니다. 범위 밖 조회로 결과가 없으면 챗봇은 예외 처리(안내)로 답합니다.
- **이름 → 구성원 ID**: BE가 DB에서 바꿉니다. AI는 질문에서 이름만 뽑아 `member_name`으로 넘깁니다 ("그 사람"이면 대화 이력에서 가져옴). 결과가 없으면 예외 안내로 답합니다.
- **동명이인**: 이번 프로젝트에서 다루지 않습니다. 가짜 이름은 세트 안에서 모두 다릅니다.
- **최종 답의 정답**: 계산 규칙(투입 가능, 교육 시급 등)이 정해진 뒤 추가합니다.
