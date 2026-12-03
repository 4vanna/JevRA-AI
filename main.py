"""AI 서버 (BE → AI). 형식은 정규화_API_명세.pdf · 챗봇_API_명세.pdf (2026-11-25)

    GET  /health                          배포 검사용 (CI·쿠버네티스, 응답 {"status": "ok"} 고정)
    GET  /api/v1/health                   서버 상태 + 판정 모델 버전 + 표준 목록 버전
    POST /api/v1/standards/refresh        BE에서 표준 목록을 다시 가져옴 (HR이 새 표준을 등록한 뒤, src/standards.py)
    POST /api/v1/normalize                프로필 1건 정규화 (MD 원문 또는 폼)
    POST /api/v1/normalize/hr-decisions   HR 확정 결과 → 별칭 저장
    POST /api/v1/chat                     질문 → query / clarify / notice (답변 문장은 만들지 않음: BE가 query로 DB를 조회해 그대로 보여 줌)
                                          query 에는 분기·찾을 것·보여줄 것·펼칠 정보(plan.py)와 조건 이름(resolved[].name)을 붙임
    POST /api/v1/chat/rank                BE가 조회한 사람 목록 → 적합도 순 + 추천 이유·미충족 조건 (src/chatbot/rank.py)
    POST /api/v1/chat/score               BE가 조회한 사람 상세 → 조건별 Jev 적합도·산점도 축·추천 순 (src/chatbot/score.py, 프로토타입)

필드 이름은 camelCase. 코드 안은 snake_case라 응답·요청 경계에서만 바꾼다.
키는 환경 변수 (TYPESAFE_API_KEY, CHATBOT_LLM_API_KEY, BE_STANDARDS_URL …)로 받는다. LLM은 챗봇 질문 해석·표준 ID 고르기·되묻는 문장에 쓴다 (정규화·랭킹은 Jev).
"""
import contextlib
import logging
import os
import re
import sys
import tempfile

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(ROOT, "src", d) for d in ("chatbot", "normalize", "preprocess")] + [os.path.join(ROOT, "src")]
import alias  # noqa: E402
import judge  # noqa: E402
import pipeline  # noqa: E402
import plan  # noqa: E402
import query  # noqa: E402
import rank  # noqa: E402
import score  # noqa: E402
import standards  # noqa: E402
from candidates import entity_types  # noqa: E402

log = logging.getLogger("jevra")


@contextlib.asynccontextmanager
async def lifespan(app):
    """시작할 때 BE에서 표준 목록을 한 번 가져온다. 주소가 없거나 실패하면 저장소 config/standard.yml로 시작"""
    if os.environ.get("BE_STANDARDS_URL"):
        try:
            log.info("표준 목록 %s", standards.apply(snake(standards.fetch()))["version"])
        except standards.StandardsError as e:
            log.error("표준 목록을 못 가져와 저장소 파일로 시작: %s", e)
    yield


app = FastAPI(title="JevRA AI", lifespan=lifespan)


def _camel_key(k):
    return re.sub(r"_([a-z0-9])", lambda m: m[1].upper(), k) if isinstance(k, str) and re.fullmatch(r"[a-z][a-z0-9_]*", k) else k


def _snake_key(k):
    return re.sub(r"[A-Z]", lambda m: "_" + m[0].lower(), k) if isinstance(k, str) and re.fullmatch(r"[a-z][a-zA-Z0-9]*", k) else k


def _keys(x, fn):
    """키 이름만 바꾼다 (값·ID·HR_REVIEW 같은 대문자 키는 그대로)."""
    if isinstance(x, dict):
        return {fn(k): _keys(v, fn) for k, v in x.items()}
    if isinstance(x, list):
        return [_keys(v, fn) for v in x]
    return x


def camel(x):
    return _keys(x, _camel_key)


def snake(x):
    return _keys(x, _snake_key)


def error(status: int, code: str, message: str, stage: str | None = None) -> JSONResponse:
    body = {"code": code, "message": message} | ({"stage": stage} if stage else {})
    return JSONResponse(status_code=status, content={"error": body})


@app.exception_handler(RequestValidationError)
def bad_json(request: Request, e: RequestValidationError):
    return error(400, "INVALID_INPUT", "요청 JSON을 읽을 수 없음")


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/api/v1/health")
def health_v1():
    return {"status": "ok", "judgeModel": judge.model_config()["model"], "standardVersion": standards.VERSION}


@app.post("/api/v1/standards/refresh")
def standards_refresh():
    """HR이 새 표준을 BE에 등록한 뒤 BE가 부른다. AI가 BE_STANDARDS_URL에서 전체 목록을 가져와 바꾼다 (본문 없음)."""
    try:
        return standards.apply(snake(standards.fetch()))
    except standards.StandardsError as e:
        status = {"NOT_CONFIGURED": 503, "FETCH_FAILED": 502}.get(e.code, 422)
        return error(status, "STANDARDS_" + e.code, str(e))


# ---------------------------------------------------------------------------
# 정규화
# ---------------------------------------------------------------------------

@app.post("/api/v1/normalize")
def normalize(body: dict):
    file_id, md, form = body.get("fileId"), body.get("markdown"), body.get("form")
    if not isinstance(file_id, str) or not file_id.strip():
        return error(400, "INVALID_INPUT", "fileId 없음")
    if (md is None) == (form is None) or (md is not None and not isinstance(md, str)) or (form is not None and not isinstance(form, dict)):
        return error(400, "INVALID_INPUT", "markdown과 form 중 하나만 보내야 함")
    member_id = body.get("memberId") or None
    try:
        if form is not None:
            s = pipeline.run(form={**snake(form), "file_id": file_id}, file_id=file_id, member_id=member_id)
        else:
            with tempfile.TemporaryDirectory() as tmp:          # 파서는 파일을 읽는다 (파일 이름은 fileId와 무관)
                path = os.path.join(tmp, "profile.md")
                with open(path, "w", encoding="utf-8") as f:
                    f.write(md)
                s = pipeline.run(path, file_id=file_id, member_id=member_id)
    except pipeline.StageError as e:
        log.exception("normalize %s", file_id)
        if e.stage == "parse":
            return error(422, "PARSE_FAILED", str(e.__cause__), "parse")
        return error(500, "STAGE_FAILED", str(e.__cause__), e.stage)
    out = s["output"]
    return {"fileId": file_id, "memberId": out["member_id"], "standardVersion": standards.VERSION, "preprocessed": camel(s["pre"]),
            "normalized": {"summary": out["summary"], "mentions": camel(out["mentions"])}}


@app.post("/api/v1/normalize/hr-decisions")
def hr_decisions(body: dict):
    decisions = body.get("decisions")
    if not isinstance(decisions, list):
        return error(400, "INVALID_INPUT", "decisions 목록 없음")
    saved, skipped, aliases = 0, [], []
    for d in decisions:
        d = d if isinstance(d, dict) else {}
        m, decision = snake(d.get("mention") or {}), d.get("decision")
        mid = m.get("mention_id") if isinstance(m, dict) else None
        try:
            if m["type"] not in entity_types() or not isinstance(m["key"], str) or not isinstance(m["context"], dict):
                raise KeyError("type")
            if decision != "EXCLUDED" and decision not in alias._ids(m["type"]):
                skipped.append({"mentionId": mid, "reason": "UNKNOWN_ID"})
                continue
            alias.save_hr(m, decision, d.get("decidedBy"))
            saved += 1
            aliases.append({"mentionId": mid, "entityType": m["type"], "aliasText": m.get("raw"), "lookupKey": m["key"],
                            "contextKey": alias.context_key(m), "standardId": decision})   # BE entity_alias에 그대로 넣을 값
        except (KeyError, TypeError, AttributeError):                 # mention 모양이 틀림
            skipped.append({"mentionId": mid, "reason": "BAD_MENTION"})
    return {"saved": saved, "skipped": skipped, "aliases": aliases}


# ---------------------------------------------------------------------------
# 챗봇
# ---------------------------------------------------------------------------

@app.post("/api/v1/chat")
def chat(body: dict):
    if "question" not in body or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(body.get("askedAt") or "")):
        return error(400, "INVALID_INPUT", "question 또는 askedAt(YYYY-MM-DD) 없음")
    req = {"question": body["question"] if isinstance(body["question"], str) else "", "askedAt": body["askedAt"],
           "history": body.get("history") or [], "pending": body.get("pending"), "option": body.get("option"), "role": body.get("role")}
    try:
        return plan.decorate(query.respond(req), req["question"], query.member_skill_ids())   # + 분기·찾을 것·보여줄 것·펼칠 정보 (plan.py)
    except Exception:                                  # 명세: 응답은 항상 200. 예상 못한 오류도 일시 오류 안내로
        log.exception("chat %s", body.get("conversationId"))
        return {"type": "notice", "reason": "TEMPORARY_ERROR"}


@app.post("/api/v1/chat/rank")
def chat_rank(body: dict):
    """요청·응답 모두 camelCase 그대로 (rank.py가 camelCase로 읽는다). 형식: docs/chatbot_rank.md"""
    try:
        return rank.rank(body)
    except rank.BadRequest as e:
        return error(400, "INVALID_INPUT", str(e))
    except Exception:                                  # 예상 못한 오류: BE 순서 그대로 (랭킹 실패로 결과를 막지 않음)
        log.exception("rank")
        cands = body.get("candidates") if isinstance(body.get("candidates"), list) else []
        return {"ranked": [{"employeeId": c.get("employeeId") if isinstance(c, dict) else None, "fitScore": None, "fitLabel": None,
                            "reasons": [], "unmet": []} for c in cands], "method": "fallback"}


@app.post("/api/v1/chat/score")
def chat_score(body: dict):
    """{question, askedAt, query(챗봇 query 응답), details(BE 사람별 상세)} → 조건별 Jev 적합도·축·순위와 쓴 프롬프트·Jev 원본 답.
    실패해도 200 (검색 결과를 막지 않음): error 와 빈 순위"""
    try:
        return score.score(body)
    except Exception as e:
        log.exception("chat/score")
        return {"error": str(e), "ranked": [], "conditions": []}
