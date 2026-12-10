# 정규화 결과 형식

파이프라인(`src/pipeline.py`)이 프로필 하나마다 만드는 결과입니다. 분기·출력 규칙은 `src/normalize/decide.py`에 있습니다.

```bash
python src/pipeline.py data/generated/V072.md --out out   # → out/normalized/V072.json
```

## 분기

| 상태 | 조건 | BE 처리 |
|---|---|---|
| `AUTO` | 규칙·별칭 판정, 또는 확신도 ≥ 자동 기준값 (고객사 0.8, 나머지 0.7) | `standard_id`로 바로 연결 |
| `EXCLUDED` | 그 칸의 대상이 아님 (예: 기술 칸의 "사업지원", 고객사 칸의 자사 SK AX) | 연결하지 않음, 검토 불필요 |
| `HR` | 확신도가 자동 기준값 미만, HR 라벨, 호출 실패, 판정 뒤 확인(고객사·연도 충돌, 기술 T1과 2차가 엇갈림) | HR 검토 목록에 올림 (0.5 이상이면 1순위 제안 포함) |

기준값은 `config/models.yml`의 `thresholds`입니다 (유형별 값은 `auto_by_type`). 대체 모델(Gemini)은 기준값을 아직 정하지 않아, 대체 모델이 판정한 건은 모두 HR로 갑니다. 재질의(0.5~자동 기준값을 상위 후보 3개로 다시 묻기)는 꺼져 있습니다 (`decide.RETRY`, #70 비교: 호출 13%로 자동 반영 13건뿐). 켜면 `by: jev-retry`가 나옵니다.

## HR 확정 결과 받기

`POST /api/v1/normalize/hr-decisions`는 항목별 처리 결과를 `saved`, `skipped`, `aliases`로 반환합니다. 저장하지 못한 항목은 `skipped`에 `reason: STORE_FAILED`로 담고, 성공한 항목만 `aliases`에 넣습니다. 같은 유형·키·문맥·mentionId의 마지막 HR 기록과 결정·담당자가 같으면 재전송해도 기록을 추가하지 않으며 저장 성공으로 응답합니다. 결정이 바뀌면 새 기록을 남깁니다.

HR이 `HR` 건을 확정하면 그 결과를 `alias.save_hr(mention, 표준 ID 또는 라벨)`로 저장합니다. 같은 표기·문맥이 다시 나오면 Jev를 부르지 않고 HR 결과를 씁니다 (`by: alias`). HR 확정 별칭은 모델 기준값과 관계없이 `AUTO`이고(결정이 `HR_REVIEW:*` 라벨이면 HR), 고객사·연도 충돌 검사로도 바뀌지 않습니다. 모델이 저장한 별칭은 저장한 모델의 기준값으로 분기하고 충돌 검사도 받습니다. 같은 표기 Jev 답 재사용(`judge.REUSE`)은 정규화 요청 한 번 안에서만 나누고, 자동 확정 기준값 이상인 답만 퍼뜨리며(낮은 답은 행마다 다시 판정), 재사용한 답은 별칭으로 다시 저장하지 않습니다. BE에서 HR 확정 결과를 AI로 넘기는 API는 BE 연동 이슈에서 정합니다.

## 프로필 단위

```json
{
  "file_id": "V072",
  "member_id": "V072",
  "summary": {"AUTO": 82, "HR": 13, "EXCLUDED": 1},
  "mentions": [ ... ]
}
```

## mention 단위

| 필드 | 설명 |
|---|---|
| `mention_id` | 원문 위치 `파일ID:줄:칸:순번` (전처리 mention과 같은 값) |
| `row_id` | 원문 행 `파일ID:줄` (같은 행의 프로젝트·고객사·역할·기술·도메인을 묶는 키) |
| `type` | `PROJECT` `CLIENT` `ROLE` `SKILL` `DOMAIN` (프로젝트 행), `TEAM` (발령 이력), `JOB` `JOB_GRADE` `SKILLSET` (직무 표 2개), `MEMBER_SKILL` (보유기술 표), `CERT_NAME` (자격증) |
| `source_field` | 원문 칸 (`project` `client` `role` `skills` `domain` `team` `job` `job_grade` `skillset` `member_skill` `cert_name`) |
| `fragment_index` | 칸 안 조각 순번 (0부터, `mention_id` 끝 숫자와 같음) |
| `raw` | 원문 표기 |
| `status` | `AUTO` / `EXCLUDED` / `HR` |
| `standard_id`, `standard_name` | `AUTO`일 때만 값, 나머지는 `null` |
| `hr_reason` | `HR`일 때만: `NEW`(표준에 없음) `UNDECIDABLE`(하나로 못 고름) `LOW_CONFIDENCE`(확신도 부족) `ERROR`(호출 실패) |
| `suggestions` | `HR`이고 확신도 0.5 이상일 때 후보 제안 `[{standard_id, name, probability}]` (확률 0.1 이상만) |
| `confidence` | 확신도 0~1 (규칙은 1.0) |
| `by` | `rule` / `alias`(이전 판정 재사용) / `jev` / `jev-retry` / `error` |
| `model_version` | 판정한 모델 버전 (예: `jev-1.13.0`). `rule`·`alias`·`error`는 `null` |
| `reason` | 판정 근거 (사람이 읽는 문장) |

## 예시

```json
{"mention_id": "V072:76:client:0", "row_id": "V072:76", "type": "CLIENT", "source_field": "client", "fragment_index": 0,
 "raw": "철도공", "status": "AUTO", "standard_id": "C18", "standard_name": "한국철도공사",
 "hr_reason": null, "suggestions": [], "confidence": 0.99, "by": "jev", "model_version": "jev-1.13.0",
 "reason": "한국철도공사 선택 (확률 0.99, 2순위 HR_REVIEW:NEW 0.01)"}

{"mention_id": "V072:76:project:0", "row_id": "V072:76", "type": "PROJECT", "source_field": "project", "fragment_index": 0,
 "raw": "한국철도공사 '24년 실적 정산 데이터 전환 2차 구축", "status": "HR", "standard_id": null, "standard_name": null,
 "hr_reason": "LOW_CONFIDENCE",
 "suggestions": [{"standard_id": "P2357", "name": "한국철도공사 2024년 실적 정산 데이터 전환 2차 구축", "probability": 0.55}],
 "confidence": 0.51, "by": "jev", "model_version": "jev-1.13.0", "reason": "... / 재질의 HR_REVIEW:UNDECIDABLE 0.32"}

{"mention_id": "V072:91:skills:0", "row_id": "V072:91", "type": "SKILL", "source_field": "skills", "fragment_index": 0,
 "raw": "사업지원", "status": "EXCLUDED", "standard_id": null, "standard_name": null,
 "hr_reason": null, "suggestions": [], "confidence": 1.0, "by": "jev", "model_version": "jev-1.13.0", "reason": "EXCLUDED 선택 (확률 1.00)"}
```

## 개발용 가상 200건 결과 (#46)

| | 건수 |
|---|---|
| AUTO | 21,742 (86.1%) |
| EXCLUDED | 174 (0.7%) |
| HR | 3,327 (13.2%) — LOW_CONFIDENCE 2,251, NEW 858, UNDECIDABLE 218 |

- 자동 처리(AUTO + EXCLUDED) 정밀도 100.0%, 위험 오류 5건 (4건은 정답지 의심)
- 재질의로 자동 반영 7건, 모두 정답
