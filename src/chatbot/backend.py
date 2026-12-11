"""백엔드 호출 모듈 (#140, JEV-204): 도구가 쓰는 백엔드 데이터를 한곳에서 가져온다.

    standards()                                  표준 목록 내보내기 (실제 API: BE_STANDARDS_URL, BE_STANDARDS_TOKEN)
    search(filters, target, asked_at)            사람 검색        POST /api/v1/employees/search      (가짜 모드: JEVRA_PEOPLE_PATH JSON)
    profile_md(employee_id)                      원문 경력서 MD    GET  /api/v1/employees/{id}/profile (가짜 모드: JEVRA_PROFILES_PATH, 기본 data/generated)
    capabilities(employee_id)                    구성원 역량      GET  /api/v1/employees/{id}         (가짜 모드: FAKE_CAPABILITIES)
    holders(member_skill_id | skillset_id)       보유자 목록      GET  /api/v1/employees/holders      (가짜 모드: FAKE_CAPABILITIES)

실제 백엔드 (#141): BE_BASE_URL (BE 주소, /api/v1 앞까지)이 있으면 위 API를 부르고, 없으면 가짜 데이터 모드.
    토큰  TOKEN(contextvar) = /chat 요청의 사용자 토큰 (main.py 가 넣음). 없으면 BE 를 부르지 않는다 (개발용 대체 토큰 없음, #214). 보이는 범위는 BE 가 토큰 권한으로 정한다
    변환  BE 응답을 도구가 쓰는 모양으로 (agent.py 결과 모양). search 는 BE 가 거른 결과라 {filtered: True} 를 붙인다 (도구가 다시 거르지 않음)

오류 분류 (BackendError.kind, #136 보정 규칙에서 그대로 사용):
    network   통신 실패·시간 초과·서버 일시 오류 (429·5xx) — 재실행 대상
    request   요청 오류·잘못된 인자·설정·4xx — 재실행 안 함
    missing   데이터 누락 (대상·경력서·파일 없음·404) — 재실행 안 함

범위 밖: Jev·LLM 호출(judge.py·llm.py).
"""
from __future__ import annotations

import contextvars
import copy
import http.client
import json
import os
from pathlib import Path
import re
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PROFILES_DIR = ROOT / "data" / "generated"
TIMEOUT_S = 30
RETRY_HTTP = (429, 500, 502, 503, 504)
ERROR_KINDS = ("network", "request", "missing")
EMPLOYEE_ID_RE = re.compile(r"[A-Za-z0-9_-]+")
TOKEN: contextvars.ContextVar[str | None] = contextvars.ContextVar("be_token", default=None)   # 요청한 사용자의 BE 토큰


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


def _http_error(e: urllib.error.HTTPError, label: str, code: str | None = None) -> BackendError:
    """code: BE 오류 본문의 code (예: NO_TEAM). 에이전트가 안내 reason 을 고를 때 쓴다"""
    if e.code == 404:
        return BackendError("missing", f"{label}을(를) 찾을 수 없음 (HTTP {e.code}): {e}", code=code)
    if e.code in RETRY_HTTP or e.code >= 500:
        return BackendError("network", f"{label}을(를) 가져오지 못함 (HTTP {e.code}): {e}", code=code)
    return BackendError("request", f"{label} 요청 오류 (HTTP {e.code}): {e}", code=code)


def _error_code(e: urllib.error.HTTPError) -> str | None:
    try:
        code = json.loads(e.read()).get("code")
    except (ValueError, AttributeError, OSError):
        return None
    return code if isinstance(code, str) else None


def _base() -> str:
    return (os.environ.get("BE_BASE_URL") or "").rstrip("/")


def _call(path: str, label: str, *, body: dict | None = None, params: dict | None = None):
    """실제 BE API 호출 (GET, body 가 있으면 POST) → JSON. 오류는 BackendError (kind 는 _http_error 규칙)"""
    url = f"{_base()}/api/v1{path}" + (f"?{urllib.parse.urlencode(params)}" if params else "")
    token = TOKEN.get()
    if not token:   # 사용자 토큰 없이는 BE 를 부르지 않는다. 환경 변수 토큰으로 대신하면 그 토큰 권한으로 조회된다 (#214)
        raise BackendError("request", f"{label}: 사용자 토큰 없음 (/api/v1/chat 에 Authorization: Bearer 필요)")
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {token}"}
    req = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode("utf-8"), headers=headers,
                                 method="GET" if body is None else "POST")
    return _request_json(req, label)


def _request_json(req: urllib.request.Request, label: str, *, read_error_code: bool = True):
    """BE JSON 전송·오류 분류 공용 경로. 인증과 주소는 호출자가 결정한다."""
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            raise _http_error(e, label, _error_code(e) if read_error_code else None) from e
        finally:
            e.close()
    except (OSError, http.client.HTTPException) as e:          # 연결 실패·끊김·타임아웃 (URLError·TimeoutError ⊂ OSError)
        raise BackendError("network", f"{label}을(를) 가져오지 못함: {e}") from e
    except ValueError as e:
        raise BackendError("network", f"{label} 응답이 JSON 이 아님: {e}") from e


def _ids(rows, key: str) -> list[str]:
    return list(dict.fromkeys(r[key] for r in rows or [] if isinstance(r, dict) and isinstance(r.get(key), str) and r[key]))


def _years(months) -> float | None:
    return round(months / 12, 1) if isinstance(months, (int, float)) and not isinstance(months, bool) else None


def _person(d: dict) -> dict:
    """BE 상세(EmployeeDetailResponse) → 도구가 쓰는 사람별 상세 {employeeId, name, careerYears, skills, projects}.
    보유기술은 보유기술 ID(MS). BE 보유기술 항목(CurrentSkillItem)에는 표준 기술 ID가 없어 standardSkillId는 지금 비어 있다
    (BE가 보내게 되면 같은 기술이 MS·S로 두 번 들어가므로 집계 aggregate.py에서 한 번만 세게 바꿔야 함). 진행 중이면 end 없음.
    MS 항목에는 숙련도(proficiency 1 하 · 2 중 · 3 상)를 붙인다 (추천 등급, evaluate.py)"""
    held = [s for s in d.get("currentSkills") or [] if isinstance(s, dict)]
    prof = {s["memberSkillId"]: s["proficiency"] for s in held if s.get("memberSkillId") and s.get("proficiency") in (1, 2, 3)}
    projects = [{"projectId": p["projectId"], "name": p.get("projectName"),
                 "roleIds": _ids(p.get("roles"), "roleId"), "skillIds": _ids(p.get("skills"), "skillId"),
                 **{field: _ids(p[key], sid) for key, field, sid in (("clients", "clientIds", "clientId"),
                                                                    ("domains", "domainIds", "domainId")) if key in p},
                 "start": p.get("startDate") or p.get("startMonth"),
                 "end": None if p.get("isOngoing") else p.get("endDate") or p.get("endMonth")}
                for p in d.get("participations") or [] if isinstance(p, dict) and p.get("projectId")]
    return {"employeeId": d["employeeId"], "name": d.get("name"), "careerYears": (d.get("career") or {}).get("totalYears"),
            "jobIds": _ids(d.get("jobSkillsets"), "jobId"),                # 집계 직무 분포 (aggregate job)
            "skillsetIds": _ids(d.get("jobSkillsets"), "skillsetId"),
            "skills": [{"skillId": i, **({"proficiency": prof[i]} if i in prof else {})}
                       for i in _ids(held, "memberSkillId") + _ids(held, "standardSkillId")], "projects": projects}


def standards(url: str | None = None) -> dict:
    """BE 표준 목록 내보내기 API 호출 (GET BE_STANDARDS_URL → {"version", "standard"})."""
    url = url or os.environ.get("BE_STANDARDS_URL")
    if not url:
        raise BackendError("request", "BE_STANDARDS_URL 없음", code="NOT_CONFIGURED")
    token = os.environ.get("BE_STANDARDS_TOKEN")
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"} if token else {})
    return _request_json(req, "표준 목록", read_error_code=False)


def search(filters: dict | None = None, target: dict | None = None, asked_at: str | None = None) -> dict:
    """사람 검색 데이터.
    실제 백엔드: POST /employees/search → {candidates, applied, unapplied, notes, filtered: True} (BE 가 거름, 권한 범위 안)
    가짜 데이터 모드: JEVRA_PEOPLE_PATH 의 JSON {candidates, projects?, askedAt?} 을 돌려준다 (도구가 거름).
    """
    if filters is not None and not isinstance(filters, dict):
        raise BackendError("request", "filters 는 dict 여야 합니다.")
    if target is not None and not isinstance(target, dict):
        raise BackendError("request", "target 은 dict 여야 합니다.")
    if _base():
        body = {"filters": filters or {}, "target": target or {}, **({"askedAt": asked_at} if asked_at else {})}   # 기준일 = 질문 날짜
        r = _call("/employees/search", "사람 검색", body=body)
        if not isinstance(r, dict) or not isinstance(r.get("items"), list):
            raise BackendError("request", "사람 검색 응답에 items 목록이 없습니다.")
        return {"candidates": [_person(d) for d in r["items"] if isinstance(d, dict) and d.get("employeeId")],
                "applied": r.get("applied"), "unapplied": r.get("unapplied") or [], "notes": r.get("notes") or [], "filtered": True}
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
    if _base():
        r = _call(f"/employees/{employee_id}/profile", "원문 경력서")
        md = r.get("markdown") if isinstance(r, dict) else None
        if not isinstance(md, str) or not md:
            raise BackendError("missing", f"원문 경력서가 없습니다: {employee_id}")
        return md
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
    if _base():
        if not EMPLOYEE_ID_RE.fullmatch(employee_id):
            raise BackendError("request", "사번 형식이 잘못되었습니다.")
        d = _call(f"/employees/{employee_id}", "구성원 역량")
        if not isinstance(d, dict):
            raise BackendError("request", "구성원 상세 응답이 객체가 아닙니다.")
        skillsets = {}
        for s in d.get("jobSkillsets") or []:
            if isinstance(s, dict) and s.get("skillsetId") and s["skillsetId"] not in skillsets:
                skillsets[s["skillsetId"]] = {k: v for k, v in (("level", s.get("level")), ("years", _years(s.get("careerMonths"))),
                                                                 ("jobId", s.get("jobId")), ("jobGradeId", s.get("jobGradeId")))
                                              if v is not None}   # jobId: BE compare.skillset, jobGradeId: compare.target.grade
        out = {"employeeId": employee_id, "skillsets": skillsets,
               "memberSkills": {s["memberSkillId"]: s["proficiency"] for s in d.get("currentSkills") or []
                                if isinstance(s, dict) and s.get("memberSkillId") and isinstance(s.get("proficiency"), int)}}
        if (years := (d.get("career") or {}).get("totalYears")) is not None:
            out["careerYears"] = years
        return out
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
    if _base():
        r = _call("/employees/holders", "보유자 목록",
                  params={"memberSkillId": member_skill_id} if has_ms else {"skillsetId": skillset_id})
        out = []
        for x in (r.get("items") if isinstance(r, dict) else None) or []:
            if not isinstance(x, dict) or x.get("level") is None:
                continue
            row = {"employeeId": x.get("employeeId"), "level": x["level"]}    # 사번 없음 = 범위 밖 익명 (BE)
            for k, v in (("name", x.get("name")), ("grade", x.get("jobGradeId", x.get("grade")))):
                if v is not None:
                    row[k] = v
            if (cy := x.get("careerYears", x.get("totalYears"))) is not None:
                row["careerYears"] = cy
            if (y := _years(x.get("careerMonths"))) is not None:
                row["years"] = y
            if x.get("years") is not None and not x.get("employeeId"):    # 익명: 연차가 years 하나로 옴 (보유기술=총 경력, 스킬셋=직무 경력)
                row["careerYears" if has_ms else "years"] = x["years"]
            out.append(row)
        return out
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
