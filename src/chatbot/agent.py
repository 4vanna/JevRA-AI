"""챗봇 에이전트 (LangGraph): 질문 → 해석·계획 → 도구 실행 → 검증 → 답변  (플로우차트 v7 ①)

    START → interpret ─(되묻기·안내)──────────────────────────→ END
                └→ plan → execute → verify ─(정상·다시 해도 같은 문제)→ answer → END   (도구 되묻기면 answer 가 clarify)
                             ↑          │
                             └─ repair ←┘ (통신 실패만, 최대 MAX_REPAIR번. 넘으면 answer 가 실패 안내)

    interpret  ⑤ 1~7: 입력 검사·질문 해석·표준 ID 연결·되묻기 (query.respond 그대로)
               도구 되묻기의 답(pending.resume + 고른 보기)이면 질문을 다시 해석하지 않음 (resume)
    plan       ⑤ 8: 목적 → 분기 ①~④ → 도구 순서 (③). 계획은 여기서 한 번
    execute    결과가 없는 단계만 순서대로 실행. 앞 단계 결과는 results 로 넘긴다
    verify     코드로 판정: error(도구 실패) / missing(필수 결과가 없거나 모양이 틀림) / mismatch(요청 조건이 검색에 그대로 안 들어감)
               + 원인(cause): 도구 오류는 도구가 붙인 kind, 결과 누락·조건 불일치는 bug
    repair     원인이 network 이고 재실행 가능한 도구일 때만. 문제 단계부터 같은 인자로 다시 (그 단계 이후 결과를 지움)
    answer     숫자는 도구 결과로 코드가 쓴다. 실패 안내는 reason(NOTICE_REASON) + 완료된 단계 결과
               응답 = BE Answer 모양 (#135, BE 가 그대로 중계): type·status(OK | NO_TEAM)·message·query·resolved·unapplied·names
                      results(사람 상세, 추천 순) · score(평가) · evidence(근거 노드, 원문은 FE 가 /profile) · compare · distribution
                      agent = {steps, repairs, problem, results(도구 원본, 큰 값은 뺌)}. graph 는 BE 가 results 로 만든다

오류 원인 (도구 오류의 kind, ERROR_KINDS)
    network       통신 실패·시간 초과·Jev 전원 실패      그 단계만 재실행 (최대 MAX_REPAIR번) → 그래도 실패면 TEMPORARY_ERROR
    request       도구가 거른 입력 오류·미지원 조건       재실행 안 함 → INVALID_INPUT
    invalid_args  명세와 다른 입력 (도구를 부르지 않음)   재실행 안 함 → INVALID_INPUT
    missing       데이터 없음 (서버 404, peers 없음 등)  재실행 안 함 → NOT_FOUND
    (BE 오류 code 가 NO_TEAM 이면 원인과 상관없이 NO_TEAM: 단기 지원인데 질문한 사람에게 팀이 없음)
    ask           사용자가 골라야 함                     재실행 안 함, 되묻기 (아래 도구 되묻기)
    bug           코드 버그·결과 모양 틀림·원인 없는 오류  재실행 안 함 → TEMPORARY_ERROR, 로그에 남김
    Jev 일부 실패는 도구 안에서 처리한다 (evaluate: 실패한 사람만 한 번 더, 그래도 실패면 None 으로 두고 계속).
    조건을 빼고 계속할 수 있는 경우도 도구가 ok + notes 로 돌려준다 (search: 지원 안 하는 조건, evidence: MD 없음).

도구 되묻기 (#137): 도구 결과 status ask (compare 비교 기준 없음, search 동명이인·기준 프로젝트 못 찾음)
    → 해석 단계 되묻기와 같은 clarify (보기 + 기타, pending). 횟수는 pending.clarifyCount 를 해석 단계와 합쳐 MAX_CLARIFY번까지
    pending.resume = {step: 멈춘 단계, query: 질문 해석 결과}. BE 는 pending 을 그대로 다시 보낸다
        사람 상세·도구 결과는 담지 않는다 (사람 1명 상세가 수 KB~30KB, BE 가 큰 pending 을 못 받음)
    보기를 고르면 질문 해석(LLM)을 건너뛰고 고른 값을 조건에 더해 도구를 다시 실행한다
        사람(employeeId) → 그 사번으로 검색 (동명이인) / 표준 ID(field·standardId) → 조건에 추가 (비교 기준)
        ponytail: 검색은 다시 부른다 (사번·이름 하나라 가벼움). 지금 되묻기는 모두 평가(Jev) 앞이라 평가를 다시 부르지 않음.
                  평가 뒤에서 되묻는 도구가 생기면 앞 단계 결과를 BE·캐시에 두는 방식이 필요
    기타를 고르면 새 질문처럼 해석 (pending 의 조건을 이어서)

검색 0명은 정상 결과: 뒤 단계는 건너뛰고(skipped) 맞지 않은 조건을 안내한다. 조건을 풀거나 다시 검색하지 않는다.

도구 형식: TOOLS[이름] 은 ToolSpec 명세 등록부 (호출하면 fn(args, prev) 실행).
    상태는 ok · error · ask · skipped 4개로 고정. error 에는 원인 kind 를 붙인다 (없으면 bug 로 봄).
    명세와 다른 입력은 도구를 부르지 않고 invalid_args 오류 (재실행 안 함).
    prev = 앞 단계 결과 {도구 이름: 결과}. 도구끼리는 서로 부르지 않는다. 데이터는 backend.py 로 직접 가져와도 된다 (compare_people).
    search_people 는 실제로 적용한 조건을 applied, 못 거른 조건을 unapplied [{field, reason}] 로 돌려준다
        applied 가 args 에서 unapplied 칸만 뺀 것과 다르면 mismatch. 못 거른 조건은 빼고 계속하고 답변에 항상 알린다 (#138)
    기준일: 질문 날짜(askedAt)를 검색·평가·집계에 같이 넘긴다 (끝난·진행 중 프로젝트 판단이 도구마다 같게)
    등록 도구 6개: search_people (search.py), evaluate_candidates (evaluate.py), get_career_evidence (evidence.py),
                  aggregate_capabilities (aggregate.py), compare_people (compare.py), ask_user (agent.py, 처리는 #137)

단독 실행 · README 표 생성:
    python -m src.chatbot.agent <도구이름> --args args.json --prev prev.json
    python -m src.chatbot.agent --sync-readme

결과 모양 (REQUIRED 칸 안. 적힌 키는 꼭 있어야 하고(SHAPE 가 검사), 다른 키는 더 넣어도 된다):
    search_people         candidates  [{"employeeId", "careerYears", "projects": [{"projectId", "roleIds", "skillIds", "start", "end"}],
                                        "skills": [{"skillId"}]}]   서버 사람별 상세 모양. 0명이면 []
    evaluate_candidates   ranked      {"conditions": [{"key", "label"}],
                                       "rows": [{"employeeId", "rank", "recommended", "scores": {조건 key: 0~1 | None}}],
                                       "axes": [조건 key 0~2개]}
                                       rows 는 순위 순 (rank 1부터, 순위 없으면 None). recommended 최대 TOP명.
                                       scores = 축 값 0~1 (등급 → 관련 프로젝트 수 → 전체 프로젝트 수, evaluate.py), 값을 모르면 None (0 아님).
                                       산점도는 axes 가 2개일 때만 (조건 1개면 경력 축 "career" 를 conditions 에 덧붙여 2개)
    get_career_evidence   evidence    [{"employeeId", "markdown", "nodes": [{"type", "id", "name", "source"}]}]
                                       type = skill·role·domain·client·project (펼칠 것), source = graph (그래프에 없는 경력은 markdown 원문)
    aggregate_capabilities bars       [{"dimension", "total", "rows": [{"id", "name", "count"}]}]   같은 사람은 한 번만 셈
    compare_people        table       {"metrics": [{"key", "label"}], "people": [{"employeeId", "values": {지표 key: 값}}],
                                       "average": {지표 key: 값}}
"""
from __future__ import annotations

import copy
from dataclasses import dataclass
import random
from datetime import date
import json
import logging
from pathlib import Path
import re
from typing import Any, Callable, TypedDict

from langgraph.graph import END, START, StateGraph

from src.chatbot.catalog import names
from src.chatbot.query import MAX_CLARIFY, OTHER, member_skill_ids, respond
from src.preprocess.preprocess import standard_snapshot
from src.chatbot import aggregate
from src.chatbot import backend
from src.chatbot import compare
from src.chatbot import evaluate
from src.chatbot import evidence
from src.normalize import judge
from src.chatbot import search
from src.chatbot.score import TOP, candidate   # TOP: 추천(카드·관계 그래프 강조) 최대 인원 (평가·근거와 같은 값)

log = logging.getLogger("jevra.agent")       # main.py 의 jevra 로거 아래

MAX_REPAIR = 2
ERROR_KINDS = ("network", "request", "invalid_args", "missing", "ask", "bug")    # 도구 오류 원인. 재실행은 network 만
NOTICE_REASON = {"network": "TEMPORARY_ERROR", "bug": "TEMPORARY_ERROR", "request": "INVALID_INPUT",
                 "invalid_args": "INVALID_INPUT", "missing": "NOT_FOUND"}       # 원인 → 실패 안내 reason (ask 는 되묻기)

# ---------------------------------------------------------------------------
# 분기 (흐름 v5.1: 목적 7개 → 분기 4개. 분기마다 찾을 것·보여줄 것·기본 펼칠 것, intent 는 세부 목적으로 그대로 둠)
# ---------------------------------------------------------------------------

BRANCH = {"employee_search": "people", "available_staff": "people", "short_term_support": "people",
          "similar_experience": "similar", "project_review": "aggregate", "skill_distribution": "aggregate", "growth_check": "growth"}
FIND = {"people": "people", "similar": "people", "aggregate": "count", "growth": "person"}
VIEW = {"people": "graph", "similar": "graph", "aggregate": "aggregate", "growth": "average"}
# 기본 펼칠 것 (말하지 않았을 때): 목업 api.js DEFAULT 와 같게. 그냥 사람 찾기는 없음, 투입·단기 지원은 지금 하는 프로젝트를 봐야 해서 프로젝트
EXPAND_DEFAULT = {"employee_search": [], "available_staff": ["project"], "short_term_support": ["project"],
                  "similar_experience": ["project", "role"], "project_review": ["skill", "role"], "skill_distribution": ["skill"],
                  "growth_check": []}
EXPAND_WORD = {"기술": "skill", "스택": "skill", "도메인": "domain", "고객사": "client", "프로젝트": "project", "역할": "role",
               "이력": "project", "경력": "project"}
# 펼칠 것 = 보여달라는 관계: 조사 "의" 뒤("사람들의 도메인") 또는 "알려줘·보여줘·뭐" 앞("도메인 알려줘"). 이름 바로 뒤("금융 도메인")는 조건
# 낱말 규칙은 LLM 해석이 없는 응답의 대비책 (정답 24개 기준 54%)
_W = "|".join(EXPAND_WORD)
EXPAND_RE = re.compile(rf"(?:의|들)\s*({_W})|({_W})\s*(?:은|는|을|를|이|가|도)?\s*(?:알려|보여|뭐|무엇|어떤|어때|정리)")

# ③ 분기별 실행 순서
ORDER = {"people": ["search_people", "evaluate_candidates", "get_career_evidence"],
         "similar": ["search_people", "evaluate_candidates", "get_career_evidence"],
         "aggregate": ["search_people", "aggregate_capabilities"],
         "growth": ["search_people", "compare_people"]}
TOOL_STATUSES = ("ok", "error", "ask", "skipped")    # 도구 결과 상태 4종 고정
ROOT = Path(__file__).resolve().parents[2]
README_START = "<!-- TOOLS_TABLE:START -->"
README_END = "<!-- TOOLS_TABLE:END -->"


def _rows(v, *keys) -> bool:
    """dict 목록이고 원소마다 keys 가 있음"""
    return isinstance(v, list) and all(isinstance(x, dict) and all(k in x for k in keys) for x in v)


def _prob(v) -> bool:
    return v is None or (isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 1)


def _ranked(v) -> bool:
    if not (isinstance(v, dict) and _rows(v.get("conditions"), "key", "label")
            and _rows(v.get("rows"), "employeeId", "rank", "recommended", "scores") and isinstance(v.get("axes"), list)):
        return False
    keys = {c["key"] for c in v["conditions"]}
    return (len(v["axes"]) <= 2 and set(v["axes"]) <= keys and sum(bool(r["recommended"]) for r in v["rows"]) <= TOP
            and all(isinstance(r["scores"], dict) and set(r["scores"]) <= keys and all(map(_prob, r["scores"].values()))
                    for r in v["rows"]))


def _ask_shape(v) -> bool:
    return (isinstance(v, dict) and isinstance(v.get("about"), str) and bool(v["about"].strip())
            and isinstance(v.get("question"), str) and bool(v["question"].strip())
            and isinstance(v.get("options"), list) and all(isinstance(o, dict) for o in v["options"]))


def _ask_user(args: dict, prev: dict) -> dict:
    """사용자에게 선택지를 제시해 되묻기를 요청한다 (이어서 실행 처리는 #137)."""
    return {"status": "ask", "ask": {"about": args["about"], "question": args["question"], "options": list(args["options"])}}


@dataclass(frozen=True)
class ToolSpec:
    """도구 명세. TOOLS[이름]은 명세이자 (args, prev)로 바로 호출할 수 있는 callable."""
    name: str
    label: str
    description: str
    module: str
    input_schema: dict
    required_key: str | None
    shape: Callable[[Any], bool] | None
    retryable: bool
    fn: Callable[[dict, dict], dict]

    def __call__(self, args: dict, prev: dict) -> dict:
        return self.fn(args, prev)

    def to_dict(self) -> dict:
        return {"name": self.name, "label": self.label, "description": self.description, "module": self.module,
                "inputSchema": self.input_schema, "requiredKey": self.required_key, "retryable": self.retryable}


def _type_ok(value: Any, expected: str) -> bool:
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "null":
        return value is None
    return False


def _validate_value(value: Any, schema: dict, path: str) -> str | None:
    expected = schema.get("type")
    if expected is not None:
        types = [expected] if isinstance(expected, str) else list(expected)
        if not any(_type_ok(value, t) for t in types):
            return f"{path} 타입이 {' | '.join(types)} 이어야 합니다."
    if "enum" in schema and value not in schema["enum"]:
        return f"{path} 값은 {', '.join(map(str, schema['enum']))} 중 하나여야 합니다."
    if isinstance(value, dict):
        for req in schema.get("required") or ():
            if req not in value:
                return f"{path}.{req} 필수 값이 없습니다."
        props = schema.get("properties") or {}
        if schema.get("additionalProperties") is False:
            if extra := sorted(set(value) - set(props)):
                return f"{path} 에 지원하지 않는 키가 있습니다: {', '.join(extra)}"
        for key, sub in props.items():
            if key in value:
                if err := _validate_value(value[key], sub, f"{path}.{key}"):
                    return err
    elif isinstance(value, list) and "items" in schema:
        for idx, item in enumerate(value):
            if err := _validate_value(item, schema["items"], f"{path}[{idx}]"):
                return err
    return None


def validate_args(spec: ToolSpec, args: Any) -> str | None:
    """도구 입력이 명세의 input_schema 와 맞는지 검사. 맞으면 None, 틀리면 이유 문장."""
    return _validate_value(args, spec.input_schema, "args")


def route(q: dict, question: str) -> dict:
    """질문 해석 → 분기·찾을 것·보여줄 것·펼칠 것. growth 는 비교할 기술(focus). 찾는 범위(내 팀·전사)는 서버가 정한다"""
    intent = q.get("intent")
    if intent == "similar_experience" and not (q.get("target") or {}).get("similarToProjectId"):
        intent = "employee_search"        # 고객사로 찾기("SK텔레콤 프로젝트에서 Java 한 사람")는 ① 사람 찾기. ② 는 기준 프로젝트가 있을 때만
    branch = BRANCH.get(intent, "people")
    # 펼칠 정보: 질문 해석 LLM 이 뽑은 것. 해석을 안 거친 응답(되묻기 보기 고르기)만 낱말 규칙으로
    said = q["expand"] if "expand" in q else list(dict.fromkeys(EXPAND_WORD[a or b] for a, b in EXPAND_RE.findall(question)))
    out = {"branch": branch, "find": FIND[branch], "view": VIEW[branch], "expand": said or EXPAND_DEFAULT.get(intent, [])}
    if branch == "growth":
        f = q.get("filters") or {}
        skills = list(dict.fromkeys([*(f.get("skillIds") or []), *(s for group in f.get("personSkills") or [] for s in group)]))
        ms = member_skill_ids()
        members = list(dict.fromkeys([*(f.get("memberSkillIds") or []), *(m for s in skills for m in ms.get(s, []))]))
        out["focus"] = {"via": "기술", "skillIds": skills, "memberSkillIds": members,
                        "skillsetIds": f.get("skillsetIds") or [], "names": [names().get(s, s) for s in skills]}
        if q.get("comparisonBasis") == "memberSkill":
            out["focus"]["requireMemberSkill"] = True
    return out


ID_FIELDS = ("skillIds", "roleIds", "domainIds", "clientIds", "projectIds")   # 검색이 ID 로 거르는 칸


def search_filters(q: dict) -> dict:
    """질문 해석 filters → 검색 조건. 모호한 조건(관련 ID 여러 개)은 칸에서 빼 anyOf 묶음으로: 그중 하나라도 해 본 사람.
    그대로 두면 검색이 ID 를 전부(AND) 요구해 0명이 된다"""
    f = {k: list(v) if isinstance(v, list) else v for k, v in (q.get("filters") or {}).items()}
    rows = [x for x in q.get("resolved") or [] if x.get("status") == "linked" and x.get("field") in ID_FIELDS and not x.get("preferred")]
    exact = {(x["field"], i) for x in rows if not x.get("vague") for i in x.get("standardIds") or []}
    groups = {}
    for x in rows:
        if x.get("vague"):
            g = groups.setdefault(x["text"], {})                      # 한 조건이 여러 칸에 걸치면 한 묶음
            g.setdefault(x["field"], []).extend(x.get("standardIds") or [])
    for g in groups.values():
        for field, ids in g.items():
            if field in f:
                f[field] = [i for i in f[field] if i not in ids or (field, i) in exact]
                if not f[field]:
                    del f[field]
    if groups := [g for g in groups.values() if any(g.values())]:
        f["anyOf"] = groups
    if q.get("intent") == "short_term_support":
        f["myTeam"] = True                                            # 단기 지원 = 팀장의 팀원 범위 (BE 가 토큰으로 거름, #138)
    return f


def plan_steps(q: dict, r: dict, asked_at: str | None = None) -> list[dict]:
    """분기 → 도구 순서와 인자. 다시 부르면 같은 계획 (repair 가 인자를 되돌릴 때). asked_at: 질문 날짜 (투입 시점·기간 판단)"""
    # 분기 ④: 기술·스킬셋은 거를 조건이 아니라 비교 기준(focus) → 검색은 대상만 (Java 없는 대상도 비교)
    filters = {} if r["branch"] == "growth" else search_filters(q)
    day = {"askedAt": asked_at} if asked_at else {}                 # 기준일 = 질문 날짜 (모든 도구 같게, #138)
    args = {"search_people": {"filters": filters, "target": q.get("target") or {}, **day},
            "evaluate_candidates": {"query": q, "askedAt": asked_at},
            "get_career_evidence": {"expand": r["expand"]},
            "aggregate_capabilities": {"dimensions": r["expand"], **day},
            "compare_people": {"focus": r.get("focus")}}
    return [{"tool": t, "args": args[t]} for t in ORDER[r["branch"]]]


# ---------------------------------------------------------------------------
# 도구 명세 등록부 (6개: 실행 도구 5개 + ask_user)
# ---------------------------------------------------------------------------

_SPECS: dict[str, ToolSpec] = {
    spec.name: spec
    for spec in (
        ToolSpec(
            name="search_people",
            label="사람 찾기",
            description="질문 조건으로 사람별 상세를 거름, 0명도 정상. 데이터는 `backend.search()`",
            module="src/chatbot/search.py",
            input_schema={
                "type": "object",
                "properties": {
                    "filters": {"type": "object"},
                    "target": {
                        "type": "object",
                        "properties": {
                            "employeeName": {"type": "string"},
                            "similarToProjectId": {"type": "string"},
                        },
                        "additionalProperties": False,
                    },
                    "askedAt": {"type": "string"},
                },
                "required": [],
                "additionalProperties": False,
            },
            required_key="candidates",
            shape=lambda v: _rows(v, "employeeId", "projects") and all(_rows(x["projects"], "projectId") for x in v),
            retryable=True,
            fn=search.run,
        ),
        ToolSpec(
            name="evaluate_candidates",
            label="항목별 평가",
            description="조건별 축 값(등급 → 관련 → 전체 프로젝트 수, 룰베이스) → 축 2개 → 추천 최대 10명",
            module="src/chatbot/evaluate.py",
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "object"},
                    "askedAt": {"type": ["string", "null"]},
                },
                "required": ["query"],
                "additionalProperties": False,
            },
            required_key="ranked",
            shape=_ranked,
            retryable=True,
            fn=evaluate.run,
        ),
        ToolSpec(
            name="get_career_evidence",
            label="경력 근거",
            description="추천 인원의 원문 경력 MD 전체 + 그래프에 있는 펼칠 것 노드 (그래프에 없는 경력은 원문 MD로, `backend.profile_md()`)",
            module="src/chatbot/evidence.py",
            input_schema={
                "type": "object",
                "properties": {
                    "expand": {
                        "type": "array",
                        "items": {"type": "string", "enum": ["skill", "role", "domain", "client", "project"]},
                    },
                },
                "required": [],
                "additionalProperties": False,
            },
            required_key="evidence",
            shape=lambda v: _rows(v, "employeeId", "markdown", "nodes") and all(_rows(x["nodes"], "type", "id", "name", "source") for x in v),
            retryable=True,
            fn=evidence.run,
        ),
        ToolSpec(
            name="aggregate_capabilities",
            label="분포 집계",
            description="검색된 사람의 기술·역할·도메인·고객사·프로젝트·직무별 인원 (화면은 트리맵)",
            module="src/chatbot/aggregate.py",
            input_schema={
                "type": "object",
                "properties": {
                    "dimensions": {
                        "type": "array",
                        "items": {"type": "string", "enum": ["skill", "role", "domain", "client", "project", "job"]},
                    },
                    "askedAt": {"type": "string"},
                },
                "required": ["dimensions"],
                "additionalProperties": False,
            },
            required_key="bars",
            shape=lambda v: _rows(v, "dimension", "total", "rows") and all(_rows(b["rows"], "id", "name", "count") for b in v),
            retryable=False,
            fn=aggregate.run,
        ),
        ToolSpec(
            name="compare_people",
            label="비교",
            description="한 명 vs 비교 집단 평균 (비교표·평균 대비 산점도)",
            module="src/chatbot/compare.py",
            input_schema={
                "type": "object",
                "properties": {
                    "focus": {"type": ["object", "null"]},
                },
                "required": [],
                "additionalProperties": False,
            },
            required_key="table",
            shape=lambda v: (isinstance(v, dict) and _rows(v.get("metrics"), "key", "label")
                             and _rows(v.get("people"), "employeeId", "values") and isinstance(v.get("average"), dict)),
            retryable=True,
            fn=compare.run,
        ),
        ToolSpec(
            name="ask_user",
            label="되묻기",
            description="사용자에게 선택지(보기)를 제시해 되묻기 요청 (이어서 실행은 #137)",
            module="src/chatbot/agent.py",
            input_schema={
                "type": "object",
                "properties": {
                    "about": {"type": "string"},
                    "question": {"type": "string"},
                    "options": {"type": "array", "items": {"type": "object"}},
                },
                "required": ["about", "question", "options"],
                "additionalProperties": False,
            },
            required_key="ask",
            shape=_ask_shape,
            retryable=False,
            fn=_ask_user,
        ),
    )
}

TOOLS: dict[str, ToolSpec] = dict(_SPECS)
REQUIRED = {name: spec.required_key for name, spec in _SPECS.items() if spec.required_key}
SHAPE = {spec.required_key: spec.shape for spec in _SPECS.values() if spec.required_key and spec.shape}
LABEL = {name: spec.label for name, spec in _SPECS.items()}


def tool_spec(name: str) -> ToolSpec | None:
    """등록된 도구 명세. 테스트에서 TOOLS[name]을 함수로 패치한 경우에도 원래 명세를 돌려준다."""
    entry = TOOLS.get(name)
    if isinstance(entry, ToolSpec):
        return entry
    return _SPECS.get(name)


def run_tool(name: str, args: Any, prev: dict | None = None) -> dict:
    """도구 하나를 명세로 입력 검사한 뒤 실행한다. 입력이 틀리면 도구를 부르지 않고 invalid_args 오류."""
    entry = TOOLS.get(name)
    if entry is None:
        return {"status": "error", "kind": "invalid_args", "error": f"알 수 없는 도구: {name}"}
    spec = tool_spec(name)
    if spec is not None and (err := validate_args(spec, args)):
        return {"status": "error", "kind": "invalid_args", "error": f"{name} 입력 오류: {err}"}
    try:
        out = entry(args, prev if prev is not None else {})
    except (backend.BackendError, judge.JevError, OSError) as e:                 # 통신·서버 응답 실패
        kind = e.kind if isinstance(e, backend.BackendError) else "network"
        log.warning("%s 실패 (%s): %s", name, kind, e)
        return {"status": "error", "kind": kind, "error": f"{type(e).__name__}: {e}"}
    except Exception as e:                                                       # 코드 버그: 다시 해도 같다
        log.exception("%s 실행 중 버그", name)
        return {"status": "error", "kind": "bug", "error": f"{type(e).__name__}: {e}"}
    if not isinstance(out, dict) or out.get("status") not in TOOL_STATUSES:
        log.error("%s 결과 상태가 잘못됨: %r", name, out.get("status") if isinstance(out, dict) else out)
        return {"status": "error", "kind": "bug", "error": f"{name} 결과 상태는 {' / '.join(TOOL_STATUSES)} 중 하나여야 합니다."}
    if out["status"] == "error" and out.get("kind") not in ERROR_KINDS:
        log.error("%s 오류에 원인(kind)이 없음: %s", name, out.get("error"))
        out = {**out, "kind": "bug"}
    return out

# ---------------------------------------------------------------------------
# 그래프
# ---------------------------------------------------------------------------

class State(TypedDict, total=False):
    req: dict               # 입력: {question, askedAt, history, pending, option, role}
    query: dict             # 질문 해석 결과 (type query)
    route: dict             # 분기·보여줄 것·펼칠 것
    steps: list             # [{tool, args}]
    results: list           # steps 와 같은 순서. 아직 안 했으면 None
    problem: dict | None    # verify: {step, tool, kind, cause, error}
    repairs: int
    response: dict          # 최종 응답


def resume(req: dict) -> State:
    """도구 되묻기의 답 → 질문을 다시 해석하지 않고, 고른 값을 조건에 더해 도구를 다시 실행"""
    r, o = req["pending"]["resume"], req["option"]
    if not isinstance(r.get("query"), dict):
        return {"response": {"type": "notice", "reason": "INVALID_INPUT"}}
    q = copy.deepcopy(r["query"])
    for k, empty in (("filters", {}), ("target", {}), ("resolved", [])):   # null 로 온 칸은 빈 값으로 (ChatContext 가 null 허용)
        if not isinstance(q.get(k), type(empty)):
            q[k] = empty
    if o.get("employeeId"):                     # 동명이인: 고른 사번으로 검색 (이름 대신)
        q.setdefault("target", {})["employeeName"] = o["employeeId"]
    elif o.get("field") and o.get("standardId"):
        if req["pending"].get("clarify") == "basis":
            from src.chatbot.query import COMPARE_FIELDS, clear_filters
            clear_filters(q.setdefault("filters", {}), COMPARE_FIELDS)
            q["resolved"] = [x for x in q.get("resolved") or [] if x.get("field") not in COMPARE_FIELDS]
            q["comparisonBasis"] = "skillset" if o["field"] == "skillsetIds" else "memberSkill"
        bucket = q.setdefault("filters", {}).setdefault(o["field"], [])
        bucket += [o["standardId"]] if o["standardId"] not in bucket else []
        label = o.get("label") or names().get(o["standardId"], o["standardId"])     # 라벨 없는 보기는 표준 이름으로
        q["resolved"].append({"text": label, "field": o["field"], "standardIds": [o["standardId"]], "status": "linked", "name": label})
    return {"query": q}


def interpret(s: State) -> State:
    p, o = s["req"].get("pending") or {}, s["req"].get("option")
    if isinstance(p.get("resume"), dict) and isinstance(o, dict) and not o.get("other"):
        return resume(s["req"])
    try:
        r = respond(s["req"])
    except Exception:
        log.exception("chat interpret 실패")
        return {"response": {"type": "notice", "reason": "TEMPORARY_ERROR"}}
    if r.get("type") != "query":
        return {"response": r}                                   # 되묻기·안내는 그대로
    n = names()
    for x in r.get("resolved") or []:
        x["name"] = x["text"] if x.get("vague") else ", ".join(n.get(i, i) for i in x.get("standardIds") or []) or None
    f = r.get("filters") or {}
    if r.get("intent") != "growth_check":
        # 검색에는 기술에서 자동 파생한 보유기술만 빼고, 직접 요청한 보유기술은 남긴다.
        explicit = {m for x in r.get("resolved") or [] if x.get("field") == "memberSkillIds" and x.get("status") == "linked"
                    and not x.get("preferred") for m in x.get("standardIds") or []}
        if remaining := [m for m in f.get("memberSkillIds") or [] if m in explicit or not f.get("skillIds")]:
            f["memberSkillIds"] = remaining
        else:
            f.pop("memberSkillIds", None)
    return {"query": r}


def plan(s: State) -> State:
    r = route(s["query"], s["req"].get("question") or "")
    steps = plan_steps(s["query"], r, s["req"].get("askedAt"))
    return {"route": r, "steps": steps, "results": [None] * len(steps), "repairs": 0}


def _no_one(results: list) -> bool:
    """앞에서 검색이 정상으로 끝났고 0명"""
    return any(r and r.get("status") == "ok" and r.get("candidates") == [] for r in results)


def execute(s: State) -> State:
    results = list(s["results"])
    for i, step in enumerate(s["steps"]):
        if results[i] is not None:
            continue
        if _no_one(results[:i]):
            results[i] = {"status": "skipped", "reason": "NO_CANDIDATES"}
            continue
        prev = {st["tool"]: r for st, r in zip(s["steps"][:i], results[:i])}
        out = run_tool(step["tool"], step["args"], prev)
        results[i] = out
        if out.get("status") != "ok":
            break                                               # 뒤 단계는 이 결과가 필요하다
    return {"results": results}


def check(step: dict, out: dict | None) -> str | None:
    """단계 하나 → 문제 종류 (없으면 None)"""
    if not isinstance(out, dict):
        return "missing"
    status = out.get("status")
    if status not in TOOL_STATUSES:
        return "missing"
    if status == "skipped":
        return None
    if status == "error":
        if out.get("kind") == "ask":                                              # 도구가 보기를 붙여 되물음 (compare 비교 기준)
            return "ask" if _ask_shape(out.get("ask")) else "missing"
        return "invalid_args" if out.get("kind") == "invalid_args" else "error"
    if status == "ask":
        return "ask" if _ask_shape(out.get("ask")) else "missing"
    spec = tool_spec(step["tool"])
    key = spec.required_key if spec else REQUIRED.get(step["tool"])
    shape = spec.shape if spec else SHAPE.get(key)
    if key and (key not in out or (shape and not shape(out[key]))):
        return "missing"
    if step["tool"] == "search_people" and not _same_conditions(step["args"], out):
        return "mismatch"
    return None


def _same_conditions(args: dict, out: dict) -> bool:
    """검색이 실제로 거른 조건(applied)이 요청 조건에서 못 거른 칸(unapplied)만 뺀 것과 같은지. 그 밖의 차이는 mismatch.
    filters·target 만 비교한다 (기준일 askedAt 은 조건이 아님)"""
    skip = {u.get("field") for u in out.get("unapplied") or [] if isinstance(u, dict)}
    got = out.get("applied") if isinstance(out.get("applied"), dict) else {}
    want_filters = {k: v for k, v in (args.get("filters") or {}).items() if k not in skip}
    got_filters = dict(got.get("filters") or {})
    for filters in (want_filters, got_filters):                # false는 같은 프로젝트 조건 없음
        if filters.get("sameProject") is False:
            filters.pop("sameProject")
    return (got_filters, got.get("target") or {}) == (want_filters, args.get("target") or {})


FIELD_LABEL = {"skillIds": "기술", "roleIds": "역할", "domainIds": "도메인", "clientIds": "고객사", "projectIds": "프로젝트",
               **search.UNSUPPORTED, "availability": "투입 시기", "period": "기간", "projectStatus": "프로젝트 상태",
               "minCareerYears": "경력", "maxCareerYears": "경력"}


def unapplied_names(q: dict, unapplied) -> list[str]:
    """반영하지 못한 조건 → 사용자가 말한 낱말. 답변에 "○○ 조건은 반영하지 못했어요" 로 (#138)
    = 질문 해석이 표준을 못 찾은 조건(unresolved) + 검색이 못 거른 칸(unapplied, 낱말이 없으면 칸 이름)"""
    out = [x["text"] for x in q.get("resolved") or [] if x.get("status") == "unresolved" and x.get("text")]
    for u in unapplied or []:
        f = u.get("field") if isinstance(u, dict) else None
        said = [x["text"] for x in q.get("resolved") or [] if x.get("field") == f and x.get("text")]   # 사용자가 말한 낱말
        out += said or [FIELD_LABEL.get(f, f)]
    return list(dict.fromkeys(x for x in out if x))


def cause(kind: str, out: dict | None) -> str:
    """문제 종류 → 원인 (ERROR_KINDS). 도구 오류는 도구가 붙인 kind, 결과 누락·조건 불일치는 코드 문제라 bug"""
    if kind == "error":
        return out["kind"] if out.get("kind") in ERROR_KINDS else "bug"
    return kind if kind in ("invalid_args", "ask") else "bug"


def verify(s: State) -> State:
    for i, (step, out) in enumerate(zip(s["steps"], s["results"])):
        if kind := check(step, out):
            return {"problem": {"step": i, "tool": step["tool"], "kind": kind, "cause": cause(kind, out or {}),
                                "error": (out or {}).get("error"), "code": (out or {}).get("code")}}
    return {"problem": None}


def after_verify(s: State) -> str:
    """재실행은 통신 실패(network)이고 명세가 재실행 가능한 도구일 때만. 다른 원인은 다시 해도 같아 바로 안내"""
    p = s["problem"]
    spec = tool_spec(p["tool"]) if p else None
    if not p or p["cause"] != "network" or (spec and not spec.retryable) or s["repairs"] >= MAX_REPAIR:
        return "answer"
    return "repair"


def repair(s: State) -> State:
    """문제 단계부터 같은 인자로 다시. 앞 단계 결과는 그대로 쓴다"""
    i = s["problem"]["step"]
    steps = plan_steps(s["query"], s["route"], s["req"].get("askedAt"))
    return {"steps": steps, "results": s["results"][:i] + [None] * (len(steps) - i), "repairs": s["repairs"] + 1}


def used_names(*values) -> dict[str, str]:
    """응답에 나온 표준 ID → 이름 (화면이 ID 대신 이름을 보여 줌). 값·키를 모두 훑는다 (memberSkills 처럼 ID 가 키인 칸)"""
    n, out = names(), {}

    def walk(v):
        if isinstance(v, str):
            if v in n:
                out[v] = n[v]
        elif isinstance(v, dict):
            for k, x in v.items():
                walk(k)
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)
    for v in values:
        walk(v)
    return dict(sorted(out.items()))


def ask_back(s: State) -> dict:
    """도구 되묻기 → 해석 단계 되묻기(query.clarify)와 같은 clarify. pending.resume 으로 해석을 건너뛰고 잇는다 (사람 상세는 담지 않음)"""
    req, q, i = s["req"], s["query"], s["problem"]["step"]
    stopped = s["results"][i]
    count = ((req.get("pending") or {}).get("clarifyCount") or 0) + 1      # 해석 단계 되묻기와 합쳐 센다
    if count > MAX_CLARIFY:
        return {"type": "notice", "reason": "TOO_MANY_CLARIFY"}
    ask = stopped["ask"]
    return {"type": "clarify", "about": ask["about"], "question": ask["question"], "options": list(ask["options"]) + [OTHER],
            "resolved": q.get("resolved") or [],
            "pending": {"intent": q.get("intent"), "filters": q.get("filters") or {}, "target": q.get("target") or {},
                        "limit": q.get("limit"), "clarify": ask["about"], "clarifyCount": count,
                        **({"comparisonBasis": q["comparisonBasis"]} if q.get("comparisonBasis") else {}),   # '기타'로 다시 해석해도 비교 기준 유지 (query.clarify 와 같은 모양)
                        "resolved": [x for x in q.get("resolved") or [] if x.get("status") == "linked"],
                        "resume": {"step": i, "query": q}}}


RESULTS_MAX = 20     # results 에 싣는 사람 수 기본값 (BE 기존 응답과 같음, 질문에 "N명"이 있으면 그 수)
DIST_KEY = {"skill": "skills", "role": "roles", "domain": "domains", "client": "clients", "project": "projects", "job": "jobs"}


MIN_PEERS = 5        # 비교군이 이보다 적으면 NOT_ENOUGH (BE compare 와 같음)


def to_compare(c: dict, people: list[dict]) -> dict | None:
    """compare_people 결과 → BE Answer.compare 모양 (#135, BE 답 2026-12-07)
    {status OK | NOT_ENOUGH, message?, basis SKILLSET | MEMBER_SKILL, skillset {id, jobId}, target, holders}
    target·범위 안 holder = {id, name, years(소수 1자리), level, grade} / 범위 밖(사번 없음) = {years(정수), level} 익명
    grade = 스킬셋 기준이면 직무등급(jobGradeId), 보유기술 기준이면 None. holders 는 본인 제외, 순서를 섞는다 (익명 보호)
    대상 경력이 없거나 비교군이 MIN_PEERS 명 미만이면 NOT_ENOUGH (target None, holders [], average 없음)"""
    if not isinstance(c.get("basis"), dict):
        return None
    who = {p.get("employeeId"): p.get("name") for p in people}
    def num(v):
        return isinstance(v, (int, float)) and not isinstance(v, bool)
    def named(x):
        return {"id": x["employeeId"], "name": x.get("name") or who.get(x["employeeId"]),
                "years": round(x["years"], 1) if num(x.get("years")) else None, "level": x.get("level"), "grade": x.get("grade")}
    def anon(x):
        return {"years": round(x["years"]) if num(x.get("years")) else None, "level": x.get("level")}
    b = c["basis"]
    me = next((x for x in c.get("points") or [] if x.get("self")), None)
    holders = [named(x) if x.get("employeeId") else anon(x) for x in c.get("points") or [] if not x.get("self")]
    random.shuffle(holders)
    no_career = not me or me.get("years") is None
    enough = not no_career and len(holders) >= MIN_PEERS
    return {"status": "OK" if enough else "NOT_ENOUGH",
            **({} if enough else {"message": "이 직원은 비교할 경력 정보가 없어요." if no_career else f"비교할 보유자가 {MIN_PEERS}명보다 적어요."}),
            "basis": "MEMBER_SKILL" if b["type"] == "memberSkill" else "SKILLSET",
            "skillset": {"id": b["id"], "jobId": b.get("jobId"), "name": b["name"]},          # BE: {id, jobId}. name 은 화면 표시용
            "target": named(me) if enough else None, "holders": holders if enough else [],
            **({"average": (c.get("table") or {}).get("average")} if enough else {})}   # 평균도 비교군이 충분할 때만 (#162)


def to_distribution(bars: list[dict]) -> dict | None:
    """aggregate_capabilities 결과 → BE Answer.distribution 모양 {totalEmployees, skills, roles, …} (#135)"""
    if not isinstance(bars, list):
        return None
    out = {"totalEmployees": max((b["total"] for b in bars), default=0)}
    for b in bars:
        out[DIST_KEY.get(b["dimension"], b["dimension"])] = [{"id": x["id"], "name": x["name"], "count": x["count"], "group": x.get("group")}
                                                            for x in b["rows"]]
    return out


def to_result(d: dict, n: dict[str, str], asked_at: str) -> dict:
    """사람 상세 → BE Answer.results 항목 모양 (#135, BE /chat 응답 기준)
    {employeeId, name, careerYears, availableFrom, jobIds, skillsetIds, memberSkillIds, projects[{projectId, name, …}]}
    availableFrom = 평가 도구와 같은 계산 (score.candidate: 진행 중 프로젝트의 가장 늦은 종료월, 없으면 기준월, 종료 미정이면 None)
    ponytail: fitScore·fitLabel·reasons·unmet 필요 여부는 BE 확인 대기 (평가는 score 에)"""
    held = [s.get("skillId") for s in d.get("skills") or [] if isinstance(s, dict) and s.get("skillId")]
    return {"employeeId": d.get("employeeId"), "name": d.get("name"), "careerYears": d.get("careerYears"),
            "availableFrom": candidate(d, asked_at)["availableFrom"], "jobIds": d.get("jobIds") or [], "skillsetIds": d.get("skillsetIds") or [],
            "memberSkillIds": [i for i in held if i.startswith("MS")],
            "projects": [{**p, "name": p.get("name") or n.get(p.get("projectId"))} for p in d.get("projects") or []]}


def slim(done: dict) -> dict:
    """agent.results 에 둘 도구 원본: 응답 다른 칸과 겹치는 큰 값(사람 상세·원문 MD)은 뺀다.
    비교 원본은 사람 정보(사번·숙련도·반올림 전 연차·순서·인원 수)를 모두 뺀다: 최소 비교군·익명화 규칙은 compare 에만 적용되므로 (#162)"""
    out = dict(done)
    if "compare_people" in out:
        b = out["compare_people"].get("basis") or {}
        out["compare_people"] = {"status": out["compare_people"].get("status"),
                                 "basis": {k: b.get(k) for k in ("type", "id", "name")}}
    if "search_people" in out:
        out["search_people"] = {**out["search_people"], "candidates": [c.get("employeeId") for c in out["search_people"].get("candidates") or []]}
    if "get_career_evidence" in out:
        out["get_career_evidence"] = {**out["get_career_evidence"],
                                      "evidence": [{k: v for k, v in e.items() if k != "markdown"} for e in out["get_career_evidence"].get("evidence") or []]}
    return out


def answer(s: State) -> State:
    p, r = s["problem"], s["route"]
    if p and p["cause"] == "ask":
        return {"response": ask_back(s)}
    done = {st["tool"]: out for i, (st, out) in enumerate(zip(s["steps"], s["results"]))
            if out and out.get("status") == "ok" and not (p and p["step"] == i)}   # 검증에서 문제난 단계 결과는 화면에 쓰지 않음
    found = (done.get("search_people") or {}).get("candidates")
    unapplied = (done.get("search_people") or {}).get("unapplied") or []
    skip, missed = {u.get("field") for u in unapplied if isinstance(u, dict)}, unapplied_names(s["query"], unapplied)
    if p and p.get("code") == "NO_TEAM":
        message = "로그인한 계정에 연결된 팀이 없어 팀원 안에서 찾을 수 없어요."
    elif p:
        label = LABEL.get(p["tool"], p["tool"])
        if s["repairs"]:
            message = f"{label} 단계를 {s['repairs']}번 다시 실행했지만 완료하지 못했어요. 완료된 결과만 보여 드려요."
        else:
            message = f"{label} 단계를 완료하지 못했어요. 완료된 결과만 보여 드려요."
    elif found == []:
        conds = [c for x in s["query"].get("resolved") or [] if x.get("status") in ("linked", "name")
                 and x.get("field") not in skip and (c := x.get("name") or x.get("text"))]
        message = "조건에 맞는 사람이 없어요." + (f" 조건: {', '.join(conds)}" if conds else "")
    else:
        message = f"조건에 맞는 {len(found)}명을 찾았어요."
    if missed and not p:                                          # 못 거른 조건은 빼고 진행했음을 항상 알린다
        message += f" {', '.join(missed)} 조건은 반영하지 못했어요."
    no_team = bool(p and p.get("code") == "NO_TEAM")               # 단기 지원인데 팀이 없음 → answer + status NO_TEAM (BE Answer)
    reason = {"reason": NOTICE_REASON[p["cause"]]} if p and not no_team and p["cause"] in NOTICE_REASON else {}
    ranked = (done.get("evaluate_candidates") or {}).get("ranked")
    order = {row["employeeId"]: i for i, row in enumerate((ranked or {}).get("rows") or [])}
    people = sorted(found or [], key=lambda d: order.get(d.get("employeeId"), len(order)))   # 추천 순 (평가 없으면 검색 순)
    people = people[:s["query"].get("limit") or RESULTS_MAX]          # BE 와 같게 앞 N명 (기본 20). score 에는 전원 (산점도)
    ev = (done.get("get_career_evidence") or {}).get("evidence")
    all_names = names()
    agent = {"steps": [{"tool": st["tool"], "status": (out or {}).get("status"), "error": (out or {}).get("error")}
                       for st, out in zip(s["steps"], s["results"])],
             "repairs": s["repairs"], "problem": p, "results": slim(done)}
    return {"response": {"type": "notice" if p and not no_team else "answer", **({} if p and not no_team else {"status": "NO_TEAM" if no_team else "OK"}),
                         **reason, "message": message, **r, "query": {**s["query"], **r},   # 분기 정보는 query 안에도 (BE Answer 에 칸이 없어 중계 때 남게)
                         "resolved": s["query"].get("resolved") or [],
                         "results": [to_result(d, all_names, s["req"].get("askedAt") or date.today().isoformat()) for d in people],
                         "score": ranked,
                         "evidence": [{k: v for k, v in e.items() if k != "markdown"} for e in ev] if ev is not None else None,  # 원문은 FE 가 /profile 로
                         "compare": to_compare(done["compare_people"], people) if "compare_people" in done else None,
                         "distribution": to_distribution(done["aggregate_capabilities"].get("bars")) if "aggregate_capabilities" in done else None,
                         "unapplied": unapplied, "names": used_names(s["query"], done), "agent": agent}}


def build():
    g = StateGraph(State)
    for name, fn in [("interpret", interpret), ("plan", plan), ("execute", execute), ("verify", verify),
                     ("repair", repair), ("answer", answer)]:
        g.add_node(name, fn)
    g.add_edge(START, "interpret")
    g.add_conditional_edges("interpret", lambda s: "plan" if s.get("query") else END, {"plan": "plan", END: END})
    g.add_edge("plan", "execute")
    g.add_edge("execute", "verify")
    g.add_conditional_edges("verify", after_verify, {"answer": "answer", "repair": "repair"})
    g.add_edge("repair", "execute")
    g.add_edge("answer", END)
    return g.compile()


GRAPH = build()


@standard_snapshot()
def run(req: dict) -> dict:
    """챗봇 요청 → 응답 (query 해석은 끝까지 실행, 되묻기·안내는 그대로)"""
    return GRAPH.invoke({"req": req})["response"]


# ---------------------------------------------------------------------------
# README 도구 표 자동 생성 · 단독 실행 CLI
# ---------------------------------------------------------------------------

def render_tools_table() -> str:
    """도구 명세 등록부(_SPECS)에서 README 도구 표를 생성한다."""
    lines = ["| 도구 | 파일 | 입력 (`*` 필수) | 필수 결과 | 재실행 | 설명 |", "|---|---|---|---|---|---|"]
    for spec in _SPECS.values():
        props = spec.input_schema.get("properties") or {}
        req = set(spec.input_schema.get("required") or ())
        inputs = ", ".join(f"`{k}`*" if k in req else f"`{k}`" for k in props) or "-"
        required_key = f"`{spec.required_key}`" if spec.required_key else "-"
        retry = "O" if spec.retryable else "X"
        lines.append(f"| {spec.label} `{spec.name}` | `{spec.module}` | {inputs} | {required_key} | {retry} | {spec.description} |")
    return "\n".join(lines)


def _replace_readme_table(content: str) -> str:
    if README_START not in content or README_END not in content:
        raise ValueError(f"README 에 {README_START} / {README_END} 표시가 없습니다.")
    head, rest = content.split(README_START, 1)
    _, tail = rest.split(README_END, 1)
    return f"{head}{README_START}\n{render_tools_table()}\n{README_END}{tail}"


def sync_readme(path: Path | str = ROOT / "README.md") -> bool:
    """README 의 도구 표를 등록부 명세로 갱신한다. 내용이 바뀌었으면 True."""
    target = Path(path)
    before = target.read_text(encoding="utf-8")
    after = _replace_readme_table(before)
    if after == before:
        return False
    target.write_text(after, encoding="utf-8")
    return True


def check_readme(path: Path | str = ROOT / "README.md") -> bool:
    """README 도구 표가 등록부 명세와 일치하면 True."""
    target = Path(path)
    content = target.read_text(encoding="utf-8")
    return _replace_readme_table(content) == content


def _load_json(path: str | None, default: Any) -> Any:
    if not path:
        return default
    with open(path, encoding="utf-8") as stream:
        return json.load(stream)


def main(argv: list[str] | None = None) -> int:
    """도구 단독 실행(--args, --prev), 명세 목록(--list), README 도구 표 갱신(--sync-readme)."""
    import argparse

    ap = argparse.ArgumentParser(description="챗봇 에이전트 도구 단독 실행 및 README 표 생성")
    ap.add_argument("tool", nargs="?", help="실행할 도구 이름 (예: search_people, aggregate_capabilities)")
    ap.add_argument("--args", dest="args_path", help="도구 입력 JSON 파일 경로")
    ap.add_argument("--prev", dest="prev_path", help="앞 단계 결과(prev) JSON 파일 경로")
    ap.add_argument("--list", action="store_true", help="등록된 도구 명세 목록(JSON) 출력")
    ap.add_argument("--sync-readme", action="store_true", help="명세 등록부로 README.md 도구 표 갱신")
    ap.add_argument("--check-readme", action="store_true", help="README.md 도구 표가 최신인지 검사")
    ap.add_argument("--readme", default=str(ROOT / "README.md"), help="대상 README 경로")
    ns = ap.parse_args(argv)

    if ns.list:
        print(json.dumps([spec.to_dict() for spec in _SPECS.values()], ensure_ascii=False, indent=2))
        return 0
    if ns.sync_readme:
        changed = sync_readme(ns.readme)
        print("README 도구 표 갱신 완료" if changed else "README 도구 표가 이미 최신입니다.")
        return 0
    if ns.check_readme:
        ok = check_readme(ns.readme)
        if not ok:
            print("README 도구 표가 명세와 다릅니다. --sync-readme 로 갱신하세요.")
        return 0 if ok else 1
    if not ns.tool:
        ap.error("실행할 도구 이름 또는 --list / --sync-readme / --check-readme 를 지정하세요.")
    try:
        args_data = _load_json(ns.args_path, {})
        prev_data = _load_json(ns.prev_path, {})
    except (OSError, ValueError) as e:
        out = {"status": "error", "kind": "invalid_args", "error": f"JSON 파일을 읽지 못했습니다: {e}"}
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 1
    if not isinstance(prev_data, dict):
        out = {"status": "error", "kind": "invalid_args", "error": "--prev JSON 은 객체({도구 이름: 결과})여야 합니다."}
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 1
    out = run_tool(ns.tool, args_data, prev_data)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out.get("status") != "error" else 1


if __name__ == "__main__":
    raise SystemExit(main())
