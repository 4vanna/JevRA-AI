# 전처리 결과 형식

프로필 md(또는 폼 JSON) 하나를 파싱·전처리한 결과입니다. 표준 ID 연결은 하지 않고, 판정할 값은 `mentions`로 넘깁니다. 정규화 결과 형식은 [normalize_output.md](normalize_output.md)에 있습니다.

폼 JSON의 `line`은 전체 표·목록 섹션에서 중복 없는 1 이상의 정수입니다. 생략하거나 `null`로 보내면 명시된 번호를 피해서 자동 할당합니다. 중복·잘못된 번호는 파싱 오류로 거부하며, 정규화 API는 `422 PARSE_FAILED`를 반환합니다.

```bash
python src/preprocess/run.py data/generated/V001.md --out out   # → out/parsed, out/preprocessed, (실패 시) out/errors.json
```

- 최상위 키는 데이터 정리(v 3.0)의 표 이름과 같습니다
- `row_id`는 원문 위치 `파일ID:줄`이고, `source_rows.id`와 같은 값입니다
- 원문 값은 바꾸지 않습니다. 정리한 값은 옆 칸에 따로 둡니다
- DB 저장 X 칸(고객커버범위, 기간 구분 `period_group`, 기술 버전, 역할 `;` 뒤 상세, 병합 프로젝트명, 수행업무의 꼬리표·항목)은 적재하지 않습니다

## 최상위

| 키 | 내용 |
|---|---|
| `file_id`, `member_id` | 파일 ID, `# 구성원 V001`의 ID |
| `source_rows` | 파싱한 모든 표 행의 원문 칸 `{id, member_id, file_id, line, section, subsection, cells}` |
| `profile_career` | `{row_id, total_years, tenure_years}` |
| `profile_job`, `member_job` | 직무 표 두 개 (아래) |
| `assignment` | 발령 이력 (아래) |
| `project` | 프로젝트 수행이력 행 (아래) |
| `core_competency` | `[{row_id, sentence}]` |
| `member_skill` | `[{row_id, category, skill, proficiency}]` |
| `certification` | `[{row_id, name, cert_type, issuer, acquired_date}]` |
| `expert_activity` | `[{row_id, title, scope, activity_type, start_date, end_date, description, errors}]` |
| `award` | `[{row_id, title, award_date, awarded_by, reason, errors}]` |
| `mentions` | 정규화할 값 하나하나 (아래) |
| `warnings` | 파싱 경고 (칸 수 불일치, 프로젝트 행 없음) |

## 공통 모양

| 모양 | 칸 | 쓰는 곳 |
|---|---|---|
| 판정 값 | `{raw, clean, key}` | 직무·직무등급·스킬셋·팀·보유기술·자격명 등. `key`는 비교용 (소문자, 공백·꾸밈 기호 제거) |
| 날짜 | `{raw, value, precision, ongoing, duration_months, error}` | `value`는 `YYYY-MM-DD`, `precision`은 day / month / year. `현재`면 `ongoing: true`, `N년 M개월`이면 `duration_months` |
| `errors` | 문자열 목록 | 날짜 형식·순서 오류, 프로젝트명 빈 값 등. 행은 버리지 않고 표시만 |

## 행별

**`profile_job` / `member_job`** (같은 스킬셋이 두 표에 한 번씩 나옵니다)

| 칸 | `profile_job` | `member_job` |
|---|---|---|
| `job`, `job_grade`, `skillset` | 판정 값 | 판정 값 |
| `level`, `career`, `career_months` | ✅ | ✅ |
| `granted_date` | 날짜 | — |
| `job_definition`, `skillset_scope` | 원문 (판정한 직무·스킬셋의 표준 문장) | — |
| `description`, `level_reason` | — | 줄 목록 |

**`assignment`**

| 칸 | 내용 |
|---|---|
| `team` | 판정 값 |
| `assignment_item` | 수행업무 칸의 역할 목록. `[출처 꼬리표]` 아래 `- 항목 — 역할` 줄의 `—` 오른쪽만. 역할이 없는 줄(동료 추정·성과노트)과 꼬리표는 넣지 않음 |
| `start_date`, `end_date`, `is_current`, `errors` | 날짜, `현재`면 `is_current: true` |

**`project`** (프로젝트 수행이력 한 행)

| 칸 | 내용 |
|---|---|
| `period_group` | `RECENT_5Y` / `5_10Y` / `OVER_10Y` (DB 저장 X, 문맥용) |
| `project` | 판정 값 + 이름에서 뽑은 `year`, `stage`, `business_type`, `suffix`, `project_code` 등 |
| `domains` | 도메인 문자열 목록 (` / `로 나눔) |
| `clients` | 고객사 목록 `{raw, clean, key, name, legal_form, admin_tags}` (` / `로 나눔, 법인 표기 분리) |
| `roles` | 역할 목록 `{raw, clean, key, role_core, detail, titles, title_only, is_description, merged_raws}` |
| `skills` | 기술 목록 `{raw, clean, key, name}` (`name`·`key`는 버전을 뺀 이름, 버전은 저장 X) |
| `achievement` | 주요성과 (줄은 `<br>`, 병합 프로젝트 줄 제외) |
| `start_date`, `end_date`, `is_internal`, `flags`, `errors` | `is_internal`: 고객사가 자사(SK AX)면 true |

## mentions

정규화(Jev 판정)할 값 하나 = mention 하나입니다. 11종입니다.

| `type` | `source_field` | 나오는 곳 |
|---|---|---|
| `PROJECT` `CLIENT` `ROLE` `SKILL` `DOMAIN` | `project` `client` `role` `skills` `domain` | 프로젝트 수행이력 행 |
| `TEAM` | `team` | 발령 이력 |
| `JOB` `JOB_GRADE` `SKILLSET` | `job` `job_grade` `skillset` | 직무 표 두 개 (행마다 따로) |
| `MEMBER_SKILL` | `member_skill` | 보유기술 |
| `CERT_NAME` | `cert_name` | 자격증 |

```json
{"mention_id": "V001:46:project:0", "type": "PROJECT", "row_id": "V001:46", "source_field": "project",
 "fragment_index": 0, "raw": "SK텔레콤 '26년 네트워크 장애 관제 유지관리", "clean": "…", "key": "…",
 "attrs": {"year": 2026, "business_type": "운영", "…": "…"},
 "context": {"project": "…", "clients": ["에스케이텔레콤"], "start": "2026-01-18", "end": null, "ongoing": true}}
```

- `mention_id` = `row_id:source_field:fragment_index` (`fragment_index`는 칸 안 순번)
- `context`는 같은 행의 다른 칸입니다. 판정 근거로만 쓰고 저장하지 않습니다

## 실패 처리

여러 파일을 처리할 때 한 파일이 실패해도 나머지를 계속 처리합니다. 실패한 파일은 `out/errors.json`에 남습니다.

```json
[{"file": "data/upload/P07.md", "stage": "parse", "error": "UnicodeDecodeError: …"}]
```

`stage`: `parse`(파일 읽기·파싱) / `preprocess`. 정규화까지 도는 `src/pipeline.py`는 `judge` / `retry` / `output` 단계도 같은 방식으로 남기고, 코드에서는 `StageError.stage`로 알 수 있습니다.
