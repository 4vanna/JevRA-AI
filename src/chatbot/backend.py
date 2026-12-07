"""백엔드 호출 모듈 (#140, JEV-204): 도구가 쓰는 백엔드 데이터를 한곳에서 가져온다.

    standards()                                  표준 목록 내보내기 (실제 API: BE_STANDARDS_URL, BE_STANDARDS_TOKEN)
    search(filters, scope)                       사람 검색 (가짜 모드: JEVRA_PEOPLE_PATH JSON)
    profile_md(employee_id)                      원문 경력서 MD (가짜 모드: JEVRA_PROFILES_PATH, 기본 data/generated)
    capabilities(employee_id)                    구성원 역량 (가짜 모드: FAKE_CAPABILITIES)
    holders(member_skill_id | skillset_id)       보유자 목록 (가짜 모드: FAKE_CAPABILITIES)

오류 분류 (BackendError.kind, #136 보정 규칙에서 그대로 사용):
    network   통신 실패·시간 초과·서버 일시 오류 (429·5xx) — 재실행 대상
    request   요청 오류·잘못된 인자·설정·4xx — 재실행 안 함
    missing   데이터 누락 (대상·경력서·파일 없음·404) — 재실행 안 함

범위 밖: 실제 백엔드 API 연결·권한·주소 환경 변수 결정(#141), Jev·LLM 호출(judge.py·llm.py).
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import re
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PROFILES_DIR = ROOT / "data" / "generated"
TIMEOUT_S = 30
RETRY_HTTP = (429, 500, 502, 503, 504)
ERROR_KINDS = ("network", "request", "missing")
EMPLOYEE_ID_RE = re.compile(r"[A-Za-z0-9_-]+")


class BackendError(RuntimeError):
    """백엔드 호출 오류. kind 로 원인(network / request / missing)을 구분한다."""

    def __init__(self, kind: str, message: str, *, code: str | None = None):
        if kind not in ERROR_KINDS:
            raise ValueError(f"지원하지 않는 오류 분류: {kind!r}")
        super().__init__(message)
        self.kind = kind
        self.code = code


# 가짜 역량 데이터 (#139·#123 칸 의미: memberSkills {MS ID: 숙련도 0~3}, skillsets {SS ID: {level 1~5, years}}, careerYears).
# 값이 없는 칸은 0으로 채우지 않고 뺀다 (숙련도 0 = "없음"과 구분).
FAKE_CAPABILITIES: dict[str, dict] = {
    "V001": {
        "careerYears": 12,
        "memberSkills": {"MS132": 3, "MS128": 3, "MS131": 2},
        "skillsets": {"SS13": {"level": 4, "years": 9}, "SS01": {"level": 3, "years": 3}},
    },
    "V002": {
        "careerYears": 7,
        "memberSkills": {"MS132": 2, "MS128": 2, "MS160": 1},
        "skillsets": {"SS13": {"level": 3, "years": 5}, "SS14": {"level": 2, "years": 2}},
    },
    "V003": {
        "memberSkills": {"MS131": 0},
        "skillsets": {},
    },
    "V014": {
        "careerYears": 17.3,
        "memberSkills": {"MS132": 2, "MS131": 1, "MS128": 2, "MS127": 2, "MS107": 3},
        "skillsets": {
            "SS13": {"level": 4, "years": 6},
            "SS14": {"level": 4, "years": 4},
            "SS06": {"level": 4, "years": 11},
            "SS08": {"level": 3, "years": 1},
        },
    },
    "V020": {
        "careerYears": 5,
        "memberSkills": {"MS132": 1, "MS128": 1},
        "skillsets": {"SS13": {"level": 2, "years": 3}, "SS01": {"level": 2, "years": 2}},
    },
    "V021": {
        "careerYears": 9,
        "memberSkills": {"MS132": 3, "MS131": 3},
        "skillsets": {"SS13": {"level": 4, "years": 7}, "SS06": {"level": 3, "years": 4}},
    },
}


def _http_error(e: urllib.error.HTTPError, label: str) -> BackendError:
    if e.code == 404:
        return BackendError("missing", f"{label}을(를) 찾을 수 없음 (HTTP {e.code}): {e}")
    if e.code in RETRY_HTTP or e.code >= 500:
        return BackendError("network", f"{label}을(를) 가져오지 못함 (HTTP {e.code}): {e}")
    return BackendError("request", f"{label} 요청 오류 (HTTP {e.code}): {e}")


def standards(url: str | None = None) -> dict:
    """BE 표준 목록 내보내기 API 호출 (GET BE_STANDARDS_URL → {"version", "standard"})."""
    url = url or os.environ.get("BE_STANDARDS_URL")
    if not url:
        raise BackendError("request", "BE_STANDARDS_URL 없음", code="NOT_CONFIGURED")
    token = os.environ.get("BE_STANDARDS_TOKEN")
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"} if token else {})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            raise _http_error(e, "표준 목록") from e
        finally:
            e.close()
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise BackendError("network", f"표준 목록을 가져오지 못함: {e}") from e
    except ValueError as e:
        raise BackendError("network", f"표준 목록 응답이 JSON 이 아님: {e}") from e


def search(filters: dict | None = None, scope: str = "all") -> dict:
    """사람 검색 데이터.
    가짜 데이터 모드: JEVRA_PEOPLE_PATH 의 JSON {candidates, projects?, teamEmployeeIds?, askedAt?} 을 돌려준다.
    """
    if filters is not None and not isinstance(filters, dict):
        raise BackendError("request", "filters 는 dict 여야 합니다.")
    if scope not in ("all", "my_team"):
        raise BackendError("request", "scope 는 all 또는 my_team 입니다.")
    path = os.environ.get("JEVRA_PEOPLE_PATH")
    if not path:
        raise BackendError("missing", "JEVRA_PEOPLE_PATH 에 사람별 상세 JSON 경로를 지정하세요.")
    try:
        with open(path, encoding="utf-8") as stream:
            data = json.load(stream)
    except FileNotFoundError as e:
        raise BackendError("missing", f"사람별 상세 파일을 찾을 수 없습니다: {e}") from e
    except ValueError as e:
        raise BackendError("request", f"사람별 상세를 읽지 못했습니다: {e}") from e
    except OSError as e:
        raise BackendError("network", f"사람별 상세를 읽지 못했습니다: {e}") from e
    if not isinstance(data, dict):
        raise BackendError("request", "사람별 상세 JSON 은 {candidates, ...} 객체여야 합니다.")
    return data


def profile_md(employee_id: str) -> str:
    """구성원 원문 경력 MD 전체.
    가짜 데이터 모드: JEVRA_PROFILES_PATH (기본 data/generated) 의 <employee_id>.md 를 읽는다.
    파일이 없으면 BackendError("missing"), 잘못된 사번·경로 이탈은 BackendError("request").
    """
    if not isinstance(employee_id, str) or not EMPLOYEE_ID_RE.fullmatch(employee_id):
        raise BackendError("request", "사번 형식이 잘못되었습니다.")
    directory = Path(os.environ.get("JEVRA_PROFILES_PATH") or DEFAULT_PROFILES_DIR).resolve()
    path = (directory / f"{employee_id}.md").resolve()
    if path.parent != directory:
        raise BackendError("request", "경력 MD 경로가 데이터 폴더를 벗어납니다.")
    if not path.is_file():
        raise BackendError("missing", f"경력 MD 를 찾을 수 없습니다: {employee_id}")
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError as e:
        raise BackendError("request", f"경력 MD 인코딩을 읽지 못했습니다: {e}") from e
    except OSError as e:
        raise BackendError("network", f"경력 MD 를 읽지 못했습니다: {e}") from e


def capabilities(employee_id: str) -> dict:
    """구성원 역량: {employeeId, careerYears?, memberSkills: {MS ID: 0~3}, skillsets: {SS ID: {level, years}}}."""
    if not isinstance(employee_id, str) or not employee_id.strip():
        raise BackendError("request", "사번이 필요합니다.")
    raw = FAKE_CAPABILITIES.get(employee_id)
    if raw is None:
        raise BackendError("missing", f"구성원 역량을 찾을 수 없습니다: {employee_id}")
    out = {
        "employeeId": employee_id,
        "memberSkills": {k: v for k, v in (raw.get("memberSkills") or {}).items() if v is not None},
        "skillsets": {
            k: {sk: sv for sk, sv in v.items() if sv is not None}
            for k, v in (raw.get("skillsets") or {}).items()
            if isinstance(v, dict)
        },
    }
    if raw.get("careerYears") is not None:
        out["careerYears"] = raw["careerYears"]
    return copy.deepcopy(out)


def holders(*, member_skill_id: str | None = None, skillset_id: str | None = None) -> list[dict]:
    """보유기술(member_skill_id) 또는 스킬셋(skillset_id) 하나의 보유자 목록.
    응답: [{employeeId, careerYears?, level, years?}]. 보유자가 없으면 [].
    """
    has_ms = isinstance(member_skill_id, str) and bool(member_skill_id.strip())
    has_ss = isinstance(skillset_id, str) and bool(skillset_id.strip())
    if has_ms == has_ss or (member_skill_id is not None and not has_ms) or (skillset_id is not None and not has_ss):
        raise BackendError("request", "member_skill_id 와 skillset_id 중 하나만 비어 있지 않은 문자열로 지정해야 합니다.")
    rows = []
    for eid, raw in sorted(FAKE_CAPABILITIES.items()):
        if has_ms:
            ms = raw.get("memberSkills") or {}
            if member_skill_id not in ms or ms[member_skill_id] is None:
                continue
            row = {"employeeId": eid, "level": ms[member_skill_id]}
            if raw.get("careerYears") is not None:
                row["careerYears"] = raw["careerYears"]
            rows.append(row)
        else:
            ss = (raw.get("skillsets") or {}).get(skillset_id)
            if not isinstance(ss, dict):
                continue
            row = {"employeeId": eid}
            if raw.get("careerYears") is not None:
                row["careerYears"] = raw["careerYears"]
            if ss.get("level") is not None:
                row["level"] = ss["level"]
            if ss.get("years") is not None:
                row["years"] = ss["years"]
            rows.append(row)
    return rows
