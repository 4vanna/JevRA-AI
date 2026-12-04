"""챗봇 에이전트 (LangGraph): 질문 → 해석·계획 → 도구 실행 → 검증 → 답변  (플로우차트 v7 ①)

    START → interpret ─(되묻기·안내)──────────────────────────→ END
                └→ plan → execute → verify ─(정상)→ answer → END
                             ↑          │
                             └─ repair ←┘ (오류·누락·조건 불일치, 최대 MAX_REPAIR번. 넘으면 answer 가 실패 안내)

    interpret  ⑤ 1~7: 입력 검사·질문 해석·표준 ID 연결·되묻기 (query.respond 그대로)
    plan       ⑤ 8: 목적 → 분기 ①~④ → 도구 순서 (③). 계획은 여기서 한 번
    execute    결과가 없는 단계만 순서대로 실행. 앞 단계 결과는 results 로 넘긴다
    verify     코드로 판정: error(도구 실패) / missing(필수 결과 없음) / mismatch(요청 조건이 검색에 그대로 안 들어감)
    repair     문제 단계부터 다시 실행: 그 단계 이후 결과를 지우고 인자를 계획대로 되돌린다
    answer     숫자는 도구 결과로 코드가 쓴다

검색 0명은 정상 결과: 뒤 단계는 건너뛰고(skipped) 맞지 않은 조건을 안내한다. 조건을 풀거나 다시 검색하지 않는다.

도구 형식: TOOLS[이름](args, prev) → {"status": "ok" | "error", <REQUIRED 칸>, ...}
    prev = 앞 단계 결과 {도구 이름: 결과}. 도구끼리는 서로 부르지 않는다.
    search_people 는 실제로 적용한 조건을 applied 로 돌려준다 (args 와 다르면 mismatch).
    지금 TOOLS 는 전부 미구현 stub (AI-1~5 에서 교체).
"""
from __future__ import annotations

import re
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from query import member_skill_ids, respond
from preprocess import _standard

MAX_REPAIR = 2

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
# 도구마다 꼭 있어야 하는 결과 칸 (없으면 missing)
REQUIRED = {"search_people": "candidates", "evaluate_candidates": "ranked", "get_career_evidence": "evidence",
            "aggregate_capabilities": "bars", "compare_people": "table"}
LABEL = {"search_people": "사람 찾기", "evaluate_candidates": "항목별 평가", "get_career_evidence": "경력 근거",
         "aggregate_capabilities": "분포 집계", "compare_people": "비교"}


def names() -> dict[str, str]:
    """표준 ID → 이름. ID 앞글자(S·MS·C·P·R·D…)가 섹션마다 달라 한 사전에 담는다."""
    out = {}
    for section, rows in _standard().items():
        for r in rows:
            if "id" in r:
                out[r["id"]] = str(next(v for k, v in r.items() if k != "id"))
    return out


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
        skills = (q.get("filters") or {}).get("skillIds") or []
        ms = member_skill_ids()
        out["focus"] = {"via": "기술", "skillIds": skills, "memberSkillIds": [m for s in skills for m in ms.get(s, [])],
                        "skillsetIds": (q.get("filters") or {}).get("skillsetIds") or [], "names": [names().get(s, s) for s in skills]}
    return out


def plan_steps(q: dict, r: dict) -> list[dict]:
    """분기 → 도구 순서와 인자. 다시 부르면 같은 계획 (repair 가 인자를 되돌릴 때)"""
    args = {"search_people": {"filters": q.get("filters") or {}, "target": q.get("target") or {}},
            "evaluate_candidates": {"query": q},
            "get_career_evidence": {"expand": r["expand"]},
            "aggregate_capabilities": {"dimensions": r["expand"]},
            "compare_people": {"focus": r.get("focus")}}
    return [{"tool": t, "args": args[t]} for t in ORDER[r["branch"]]]


# ---------------------------------------------------------------------------
# 도구 (stub: AI-1~5 에서 교체)
# ---------------------------------------------------------------------------

def _stub(issue: str):
    def tool(args: dict, prev: dict) -> dict:
        return {"status": "error", "error": f"미구현 ({issue})"}
    return tool


TOOLS = {"search_people": _stub("AI-1"), "evaluate_candidates": _stub("AI-2"), "get_career_evidence": _stub("AI-3"),
         "aggregate_capabilities": _stub("AI-4"), "compare_people": _stub("AI-5")}


# ---------------------------------------------------------------------------
# 그래프
# ---------------------------------------------------------------------------

class State(TypedDict, total=False):
    req: dict               # 입력: {question, askedAt, history, pending, option, role}
    query: dict             # 질문 해석 결과 (type query)
    route: dict             # 분기·보여줄 것·펼칠 것
    steps: list             # [{tool, args}]
    results: list           # steps 와 같은 순서. 아직 안 했으면 None
    problem: dict | None    # verify: {step, tool, kind, error}
    repairs: int
    response: dict          # 최종 응답


def interpret(s: State) -> State:
    try:
        r = respond(s["req"])
    except Exception:
        return {"response": {"type": "notice", "reason": "TEMPORARY_ERROR"}}
    if r.get("type") != "query":
        return {"response": r}                                   # 되묻기·안내는 그대로
    n = names()
    for x in r.get("resolved") or []:
        x["name"] = x["text"] if x.get("vague") else ", ".join(n.get(i, i) for i in x.get("standardIds") or []) or None
    (r.get("filters") or {}).pop("memberSkillIds", None)    # /api/v1/chat 과 같게: 서버 검색이 같은 기술의 보유기술까지 모두 요구하지 않게
    return {"query": r}


def plan(s: State) -> State:
    r = route(s["query"], s["req"].get("question") or "")
    steps = plan_steps(s["query"], r)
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
        try:
            out = TOOLS[step["tool"]](step["args"], prev)
        except Exception as e:
            out = {"status": "error", "error": f"{type(e).__name__}: {e}"}
        results[i] = out
        if out.get("status") != "ok":
            break                                               # 뒤 단계는 이 결과가 필요하다
    return {"results": results}


def check(step: dict, out: dict | None) -> str | None:
    """단계 하나 → 문제 종류 (없으면 None)"""
    if out is None:
        return "missing"
    if out.get("status") == "skipped":
        return None
    if out.get("status") != "ok":
        return "error"
    if REQUIRED[step["tool"]] not in out:
        return "missing"
    if step["tool"] == "search_people" and out.get("applied") != step["args"]:
        return "mismatch"
    return None


def verify(s: State) -> State:
    for i, (step, out) in enumerate(zip(s["steps"], s["results"])):
        if kind := check(step, out):
            return {"problem": {"step": i, "tool": step["tool"], "kind": kind, "error": (out or {}).get("error")}}
    return {"problem": None}


def after_verify(s: State) -> str:
    if not s["problem"]:
        return "answer"
    return "repair" if s["repairs"] < MAX_REPAIR else "answer"


def repair(s: State) -> State:
    """문제 단계부터 다시. 앞 단계 결과는 그대로 쓴다.
    ponytail: 원인 상관없이 같은 인자로 다시 실행. 원인별 보정(Jev 크기 거절 → 나눠 묻기 등)은 도구가 생기면 여기에 추가"""
    i = s["problem"]["step"]
    steps = plan_steps(s["query"], s["route"])
    return {"steps": steps, "results": s["results"][:i] + [None] * (len(steps) - i), "repairs": s["repairs"] + 1}


def answer(s: State) -> State:
    p, r = s["problem"], s["route"]
    done = {st["tool"]: out for st, out in zip(s["steps"], s["results"]) if out and out.get("status") == "ok"}
    found = (done.get("search_people") or {}).get("candidates")
    if p:
        message = f"{LABEL[p['tool']]} 단계를 {s['repairs']}번 다시 실행했지만 완료하지 못했어요. 완료된 결과만 보여 드려요."
    elif found == []:
        conds = [x.get("name") or x["text"] for x in s["query"].get("resolved") or [] if x.get("status") in ("linked", "name")]
        message = "조건에 맞는 사람이 없어요." + (f" 조건: {', '.join(conds)}" if conds else "")
    else:
        message = f"조건에 맞는 {len(found)}명을 찾았어요."
    return {"response": {"type": "notice" if p else "answer", "message": message, **r, "query": s["query"],
                         "steps": [{"tool": st["tool"], "status": (out or {}).get("status"), "error": (out or {}).get("error")}
                                   for st, out in zip(s["steps"], s["results"])],
                         "results": done, "repairs": s["repairs"], "problem": p}}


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


def run(req: dict) -> dict:
    """챗봇 요청 → 응답 (query 해석은 끝까지 실행, 되묻기·안내는 그대로)"""
    return GRAPH.invoke({"req": req})["response"]
