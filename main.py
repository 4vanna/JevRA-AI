"""AI 서버 (BE → AI). 형식은 정규화_API_명세.pdf · 챗봇_API_명세.pdf (2026-11-25)

    GET  /health                          배포 검사용 (CI·쿠버네티스, 응답 {"status": "ok"} 고정)
    GET  /api/v1/health                   서버 상태 + 판정 모델 버전 + 표준 목록 버전
    POST /api/v1/standards/refresh        BE에서 표준 목록을 다시 가져옴 (HR이 새 표준을 등록한 뒤, src/standards.py)
    POST /api/v1/normalize                프로필 1건 정규화 (MD 원문 또는 폼)
    POST /api/v1/normalize/hr-decisions   HR 확정 결과 → 별칭 저장
    POST /api/v1/chat                     질문 → 에이전트 (src/chatbot/agent.py): 해석 → 도구 실행 계획 → 실행 → 검증·보정 → 답변
                                          Authorization: Bearer <사용자 토큰> 이 오면 그 요청의 BE 호출에 그대로 쓴다 (backend.TOKEN)
                                          되묻기(clarify)·안내(notice)는 해석 단계에서 바로

필드 이름은 camelCase. 코드 안은 snake_case라 응답·요청 경계에서만 바꾼다.
키는 환경 변수 (TYPESAFE_API_KEY, CHATBOT_LLM_API_KEY, BE_STANDARDS_URL …)로 받는다. LLM은 챗봇 질문 해석·표준 ID 고르기·되묻는 문장에 쓴다 (정규화는 Jev).
"""
import contextlib
import logging
import os
import re
import tempfile
from datetime import date

from pydantic import BaseModel, ConfigDict, StrictBool, StrictInt, StrictStr, ValidationError, field_validator, model_validator

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from src.chatbot import agent
from src.normalize import alias
from src.chatbot import backend
from src.normalize import judge
from src import pipeline
from src import standards
from src.normalize.candidates import entity_types  # noqa: E402
from src.preprocess.preprocess import standard_snapshot  # noqa: E402

log = logging.getLogger("jevra")


@contextlib.asynccontextmanager
async def lifespan(app):
    """마지막 표준·별칭을 복원한 뒤 BE 갱신을 시도한다. 실패하면 복원한 목록 유지."""
    try:
        standards.restore()
    except standards.StandardsError as e:
        log.error("저장된 표준 목록 복원 실패: %s", e)
    if os.environ.get("BE_STANDARDS_URL"):
        try:
            log.info("표준 목록 %s", standards.apply(snake(backend.standards()))["version"])
        except (backend.BackendError, standards.StandardsError) as e:
            log.error("표준 목록을 못 가져와 현재 목록(%s) 유지: %s", standards.VERSION, e)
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
@standard_snapshot()
def health_v1():
    return {"status": "ok", "judgeModel": judge.model_config()["model"], "standardVersion": standards.VERSION}


@app.post("/api/v1/standards/refresh")
def standards_refresh():
    """HR이 새 표준을 BE에 등록한 뒤 BE가 부른다. AI가 BE_STANDARDS_URL에서 전체 목록을 가져와 바꾼다 (본문 없음)."""
    try:
        return standards.apply(snake(backend.standards()))
    except backend.BackendError as e:
        code = "NOT_CONFIGURED" if e.code == "NOT_CONFIGURED" else "FETCH_FAILED"
        status = 503 if code == "NOT_CONFIGURED" else 502
        return error(status, "STANDARDS_" + code, str(e))
    except standards.StandardsError as e:
        status = {"NOT_CONFIGURED": 503, "FETCH_FAILED": 502, "STORE_FAILED": 500}.get(e.code, 422)
        return error(status, "STANDARDS_" + e.code, str(e))


# ---------------------------------------------------------------------------
# 정규화
# ---------------------------------------------------------------------------

class NormalizeRequest(BaseModel):
    model_config = ConfigDict(extra="allow", strict=True)
    fileId: StrictStr
    markdown: StrictStr | None = None
    form: dict | None = None

    @field_validator("fileId")
    @classmethod
    def not_blank(cls, v):
        if not v.strip():
            raise ValueError("빈 fileId")
        return v

    @model_validator(mode="after")
    def one_source(self):
        if (self.markdown is None) == (self.form is None):
            raise ValueError("markdown과 form 중 하나만")
        return self


@app.post("/api/v1/normalize")
@standard_snapshot()
def normalize(body: dict):
    try:
        req = NormalizeRequest.model_validate(body)
    except ValidationError as e:
        if any(err["loc"][:1] == ("fileId",) for err in e.errors()):
            return error(400, "INVALID_INPUT", "fileId 없음")
        return error(400, "INVALID_INPUT", "markdown과 form 중 하나만 보내야 함")
    file_id, md, form = req.fileId, req.markdown, req.form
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
        return error(500, "STAGE_FAILED", "정규화 처리 중 오류가 발생했습니다", e.stage)   # 상세는 로그에만 (경로·모델 응답이 섞일 수 있음)
    out = s["output"]
    return {"fileId": file_id, "memberId": out["member_id"], "standardVersion": standards.VERSION, "preprocessed": camel(s["pre"]),
            "normalized": {"summary": out["summary"], "mentions": camel(out["mentions"])}}


@app.post("/api/v1/normalize/hr-decisions")
@standard_snapshot()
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
        except OSError:
            log.exception("HR 결정 저장 실패: %s", mid)
            skipped.append({"mentionId": mid, "reason": "STORE_FAILED"})
    return {"saved": saved, "skipped": skipped, "aliases": aliases}


# ---------------------------------------------------------------------------
# 챗봇
# ---------------------------------------------------------------------------

class ChatContext(BaseModel):
    model_config = ConfigDict(extra="allow", strict=True)
    intent: StrictStr | None = None
    filters: dict | None = None
    target: dict | None = None
    resolved: list[dict] | None = None
    limit: StrictInt | None = None


class ChatResume(BaseModel):
    model_config = ConfigDict(extra="allow", strict=True)
    query: ChatContext
    step: StrictStr | None = None


class ChatPending(ChatContext):
    clarify: StrictStr | None = None
    clarifyCount: StrictInt = 0
    resume: ChatResume | None = None


class ChatTurn(BaseModel):
    model_config = ConfigDict(extra="allow", strict=True)
    role: StrictStr
    text: StrictStr
    query: ChatContext | None = None


class ChatOption(BaseModel):
    model_config = ConfigDict(extra="allow", strict=True)
    label: StrictStr | None = None
    field: StrictStr | None = None
    standardId: StrictStr | None = None
    employeeId: StrictStr | None = None
    employeeName: StrictStr | None = None
    intent: StrictStr | None = None
    other: StrictBool = False
    availability: dict[str, StrictStr] | None = None


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="allow", strict=True)
    question: StrictStr
    askedAt: StrictStr
    history: list[ChatTurn] | None = None
    pending: ChatPending | None = None
    option: ChatOption | None = None
    role: StrictStr | None = None


@app.post("/api/v1/chat")
def chat(body: dict, request: Request):
    try:
        ChatRequest.model_validate(body)
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", body["askedAt"]):
            raise ValueError("askedAt")
        date.fromisoformat(body["askedAt"])
    except (ValidationError, ValueError):
        return error(400, "INVALID_INPUT", "question·askedAt(YYYY-MM-DD)·history·pending·option 형식 오류")
    req = {"question": body["question"], "askedAt": body["askedAt"],
           "history": body.get("history") or [], "pending": body.get("pending"), "option": body.get("option"), "role": body.get("role")}
    auth = request.headers.get("authorization") or ""
    token = backend.TOKEN.set(auth[7:].strip() if auth[:7].lower() == "bearer " else None)   # 이 요청의 BE 호출에만 (저장하지 않음)
    try:
        return agent.run(req)
    except Exception:                                  # 명세: 응답은 항상 200. 예상 못한 오류도 일시 오류 안내로
        log.exception("chat %s", body.get("conversationId"))
        return {"type": "notice", "reason": "TEMPORARY_ERROR"}
    finally:
        backend.TOKEN.reset(token)
