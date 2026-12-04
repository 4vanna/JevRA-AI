"""JevRA-AI main.app + 아래 (local/ai 는 JevRA-AI 복사본. 질문 해석 src/chatbot/query.py 도 local 에서 고친 것)

    POST /api/v1/chat                     질문 해석(query.respond) + 조건 이름(name), 같은 기술의 보유기술 칸은 뺌
                                          (로컬 서버 검색은 skillMatch all 이라 MS132·MS160 을 둘 다 요구하게 됨)
    POST /api/v1/agent/chat               새 흐름 (src/chatbot/agent.py, LangGraph). 도구는 아직 stub
    POST /api/v1/chat/score               조건별 적합도 (score.py): 사실 조건은 그래프 근거 규칙, 판단 조건은 Jev. 프롬프트·원본 답 포함
    GET  /api/v1/standards/catalog/{type} 표준 목록 → 클라이언트 표준 화면 모양 (config/standards.json 의 columns 순서)
    POST /api/v1/standards/names          {ids: [...]} → {ID: 이름}. 그래프·카드에 ID 대신 이름을 보이려고
"""
import collections

import main  # 먼저: src 하위 폴더를 sys.path 에 넣는다
import agent
import score
from preprocess import _standard
from agent import names, route
from query import respond

main.app.router.routes = [r for r in main.app.router.routes if getattr(r, "path", None) != "/api/v1/chat"]


@main.app.post("/api/v1/chat")
def chat(body: dict):
    try:
        r = respond(body)
    except Exception:
        main.log.exception("chat")
        return {"type": "notice", "reason": "TEMPORARY_ERROR"}
    if r.get("type") == "query":
        n = names()
        for x in r.get("resolved") or []:
            x["name"] = x["text"] if x.get("vague") else ", ".join(n.get(i, i) for i in x.get("standardIds") or []) or None
        (r.get("filters") or {}).pop("memberSkillIds", None)
        r.update(route(r, body.get("question") or ""))
    return r


@main.app.post("/api/v1/agent/chat")
def agent_chat(body: dict):
    """새 흐름 (플로우차트 v7): 해석 → 계획 → 도구 실행 → 검증·보정 → 답변. 도구가 다 생기면 /api/v1/chat 을 대신함"""
    try:
        return agent.run(body)
    except Exception:
        main.log.exception("agent/chat")
        return {"type": "notice", "reason": "TEMPORARY_ERROR"}


@main.app.post("/api/v1/chat/score")
def chat_score(body: dict):
    try:
        return score.score(body)
    except Exception as e:
        main.log.exception("chat/score")
        return {"error": str(e), "ranked": [], "conditions": []}


def catalog(kind: str) -> list[list[str]] | None:
    s, n = _standard(), names()
    s_ = lambda v: "" if v is None else str(v)
    joined = lambda pairs, key: {k: ", ".join(n.get(i, i) for i in v) for k, v in _group(pairs, key).items()}
    if kind == "company":
        return [[r["id"], r["client"], s_(r["legal_name"]), s_(r["english_abbreviation"]), s_(r["group_name"])] for r in s["client"]]
    if kind == "project":
        clients, domains = joined(s["project_client"], "client_id"), joined(s["project_domain"], "domain_id")
        return [[r["id"], r["name"], clients.get(r["id"], ""), domains.get(r["id"], ""), s_(r["project_year"]), s_(r["business_type"])]
                for r in s["project"]]
    if kind == "domain":
        count = collections.Counter(r["domain_id"] for r in s["project_domain"])
        return [[r["id"], r["domain"], str(count[r["id"]])] for r in s["domain"]]
    simple = {"skill": ("skill", "skill", "kind"), "role": ("role", "role"), "job": ("job", "job", "job_definition"),
              "grade": ("job_grade", "job_grade"), "skillset": ("skillset", "skillset", "job_id", "skillset_scope"),
              "team": ("team", "team", "from_year", "to_year")}
    if kind not in simple:
        return None
    section, *cols = simple[kind]
    return [[r["id"], *(n.get(r[c], s_(r[c])) if c == "job_id" else s_(r[c]) for c in cols)] for r in s[section]]


def _group(pairs, key):
    out = collections.defaultdict(list)
    for p in pairs:
        out[p["project_id"]].append(p[key])
    return out


@main.app.get("/api/v1/standards/catalog/{kind}")
def standards_catalog(kind: str):
    rows = catalog(kind)
    return main.error(404, "NOT_FOUND", f"표준 종류 없음: {kind}") if rows is None else {"rows": rows}


@main.app.post("/api/v1/standards/names")
def standards_names(body: dict):
    n = names()
    return {i: n[i] for i in body.get("ids") or [] if isinstance(i, str) and i in n}


app = main.app
