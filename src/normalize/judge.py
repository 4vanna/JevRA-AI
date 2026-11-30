"""Jev 판정: 규칙으로 못 끝낸 mention을 Jev(TypeSafe AI)의 choice 질문으로 판정한다.

요청 하나 = 원문 행 하나 (state = 행 문맥, questions = 그 행의 mention들)
보기 = 후보(candidates.py) + EXCLUDED · HR_REVIEW 라벨 (질문당 255개 이하)
기술은 standard가 530개라 2단계: 종류(15개) 고르기 → 그 종류 기술 + 글자 유사 후보 중 고르기

판정 순서: HR 별칭 → 호출 전 규칙 → 모델 별칭 → Jev (alias.py). Jev 판정은 별칭으로 저장
호출: 캐시(out/cache/judge/) → default 모델 → 실패 시 fallback 모델 (config/models.yml)
      → 그래도 실패하면 그 호출의 mention은 HR_REVIEW:UNDECIDABLE (by: "error")

결과 (mention 하나):
    {"mention_id", "decision", "by": "rule" | "alias" | 모델 키("jev" 등) | "error", "confidence", "probabilities"(상위 3), "reason"}
"""
from __future__ import annotations

import collections
import functools
import hashlib
import json
import os
import threading
import time
import urllib.error
import urllib.request

import yaml

import alias
from candidates import ROOT, _standard, clients_in_name, entity_types, index, resolve, year_conflict

LABELS = ("EXCLUDED", "HR_REVIEW:UNDECIDABLE", "HR_REVIEW:NEW")
MAX_OPTIONS = 255
CACHE_DIR = os.path.join(ROOT, "out", "cache", "judge")   # 같은 요청은 다시 호출하지 않는다
USE_CACHE = True        # 재현성 시험(같은 질문 두 번 호출)에서만 끈다
TYPE_NAMES = {"PROJECT": "프로젝트", "CLIENT": "고객사", "ROLE": "역할", "SKILL": "기술",
              "CERT_NAME": "자격증", "DOMAIN": "도메인", "TEAM": "팀", "JOB": "직무", "JOB_GRADE": "직무등급",
              "SKILLSET": "스킬셋", "MEMBER_SKILL": "보유기술"}


# ---------------------------------------------------------------------------
# 설정
# ---------------------------------------------------------------------------

class JevError(RuntimeError):
    """판정 모델 호출 실패 (키 없음, 재시도 후에도 HTTP·연결 오류)"""


@functools.lru_cache(maxsize=None)
def models() -> dict:
    """models.yml 전체. eval에서 default·fallback을 바꿔 쓸 수 있게 dict 그대로 둔다."""
    with open(os.path.join(ROOT, "config", "models.yml"), encoding="utf-8") as f:
        return yaml.safe_load(f)


def model_config(name: str | None = None) -> dict:
    return models()["models"][name or models()["default"]]


def auto_threshold(model: str | None, kind: str | None = None) -> float | None:
    """그 모델의 자동 확정 기준값. 유형별 값(auto_by_type)이 있으면 그 값, 미측정(None)이면 자동 확정·별칭 저장 안 함.
    모델 키가 아니면(rule·alias·error) 기본 모델 기준."""
    t = model_config(model if model in models()["models"] else None)["thresholds"]
    return (t.get("auto_by_type") or {}).get(kind, t.get("auto"))


@functools.lru_cache(maxsize=None)
def api_key(model: str | None = None) -> str:
    """환경 변수 → 없으면 저장소 루트 .env에서 읽는다."""
    name = model_config(model)["api_key_env"]
    if os.environ.get(name):
        return os.environ[name]
    path = os.path.join(ROOT, ".env")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                if line.startswith(f"{name}="):
                    return line.split("=", 1)[1].strip()
    raise JevError(f"{name}이 없습니다 (.env 또는 환경 변수)")


@functools.lru_cache(maxsize=None)
def decisions() -> dict:
    with open(os.path.join(ROOT, "config", "entity_types.yml"), encoding="utf-8") as f:
        return yaml.safe_load(f)


# ---------------------------------------------------------------------------
# 보기 설명: 후보 ID → standard 칸 (candidate_fields, *_id는 이름으로)
# ---------------------------------------------------------------------------

@functools.lru_cache(maxsize=None)
def _by_id() -> dict:
    return {x["id"]: x for s in ("project", "client", "skill", "role", "certification", "domain",
                                  "team", "job", "job_grade", "skillset", "member_skill")
            for x in _standard()[s] if isinstance(x, dict) and "id" in x}


def describe(kind: str, cid: str) -> str:
    item = _by_id()[cid]
    parts = []
    for f in entity_types()[kind]["candidate_fields"]:
        v = item.get(f)
        if v in (None, "", []):
            continue
        if f.endswith("_id"):
            v = _by_id().get(v, {}).get("name", v)
        parts.append(v if f == "name" else f"{f}: {v}")
    return " / ".join(str(p) for p in parts)


def options(kind: str, candidate_ids: list[str]) -> dict[str, str]:
    labels = decisions()["decisions"]
    opts = {cid: describe(kind, cid) for cid in candidate_ids[: MAX_OPTIONS - len(LABELS)]}
    opts.update({lb: labels[lb] for lb in LABELS})
    return opts


# ---------------------------------------------------------------------------
# 질문
# ---------------------------------------------------------------------------

def state_text(ctx: dict) -> str:
    """행 문맥 (요청의 state). 값이 있는 칸만."""
    names = {"project": "프로젝트", "clients": "고객사", "domains": "도메인", "start": "시작", "end": "종료",
             "ongoing": "진행 중", "duration_months": "기간(개월)", "period_group": "기간 구분",
             "cert_type": "자격 구분", "acquired": "취득일", "name": "자격명", "issuer": "발급기관",
             "job": "직무", "job_grade": "직무등급", "skillset": "스킬셋", "category": "분류",
             "question": "사용자 질문"}           # 챗봇 질의 (src/chatbot/query.py)
    parts = []
    for k, label in names.items():
        v = ctx.get(k)
        if v in (None, "", [], False):
            continue
        parts.append(f"{label}: {', '.join(v) if isinstance(v, list) else v}")
    return " / ".join(parts)


def instructions(m: dict, extra: str = "") -> str:
    kind = m["type"]
    spec = entity_types()[kind]
    attrs = {k: m["attrs"].get(k) for k in spec.get("attrs", []) if m["attrs"].get(k) not in (None, "", [])}
    lines = [f"원문 {TYPE_NAMES[kind]} \"{m['raw']}\"이(가) 어느 보기에 해당하는지 고른다.{extra}"]
    if attrs:
        lines.append("전처리 값: " + ", ".join(f"{k}={v}" for k, v in attrs.items()))
    lines += ["기준:"] + [f"- {c}" for c in decisions()["common_criteria"] + spec["criteria"]]
    return "\n".join(lines)


@functools.lru_cache(maxsize=None)
def skill_kinds() -> dict[str, list[str]]:
    kinds = collections.defaultdict(list)
    for s in _standard()["skill"]:
        kinds[s["kind"]].append(s["id"])
    return dict(kinds)


KIND_TOP = 2    # 2단계 후보: 확률 상위 종류 2개의 기술 (종류가 애매한 경우 대비, 49+49+10 < 255)


def kind_question(m: dict) -> dict:
    """기술 1단계: 종류 고르기. 라벨(EXCLUDED·HR 검토)은 넣지 않는다.
    낯선 표기가 종류 단계에서 멈추거나 EXCLUDED(사람이 안 봄)로 빠지지 않게, 판정은 모두 2단계에서."""
    criteria = {k: f"{k} (예: {', '.join(_by_id()[i]['name'] for i in ids[:5])})" for k, ids in skill_kinds().items()}
    return {"type": "choice", "criteria": criteria,
            "instructions": instructions(m, " 먼저 기술의 종류를 고른다. 표기가 낯설어도 가장 가까운 종류를 고른다.")}


# T1: 기술 조각이 기술인지 따로 묻는다. 확신도 T1_MIN 이상으로 "기술 아님"일 때만 EXCLUDED.
# #44 결과: 업무 표기(인프라 구축, SW 납품)를 EXCLUDED 대신 HR로 보내던 50건 해결. 기준 없이 쓰면 틀린 EXCLUDED 400건+
T1_SPLIT = True
T1_MIN = 0.8
# T1이 "기술 아님"이어도 바로 EXCLUDED 하지 않고 2차(보기에 EXCLUDED 포함)로 한 번 더 묻는다.
# 2차도 특정 기술을 못 고르면(EXCLUDED·NEW·판단 불가) EXCLUDED, 특정 기술을 고르면 엇갈림 → HR. EXCLUDED는 사람이 안 봐서 틀리면 기술이 사라진다 (NugGet·Motkito)
T1_SECOND_OPINION = True


def t1_question(m: dict) -> dict:
    """T1: 기술 칸 조각이 기술인지. 아니면 EXCLUDED (업무·역량·역할 이름)."""
    return {"type": "choice", "criteria": {
        "SKILL": "기술 이름이다: 언어·프레임워크·DB·도구·제품·플랫폼 (표기가 낯설거나 오타·한글 표기여도)",
        "NOT_SKILL": "기술이 아니다: 업무·작업 내용·역량·역할 이름 (사업제안, 컨설팅, PM)"},
        "instructions": f"원문 기술 칸 조각 \"{m['raw']}\"이(가) 기술 이름인지 고른다."}


def item_question(m: dict, candidate_ids: list[str]) -> dict:
    return {"type": "choice", "instructions": instructions(m), "criteria": options(m["type"], candidate_ids)}


# ---------------------------------------------------------------------------
# 호출
# ---------------------------------------------------------------------------

RETRY_HTTP = (429, 500, 502, 503, 504)     # 제한 초과·서버 오류만 재시도 (400 안전 필터 등은 바로 실패)


CALLS = collections.Counter()      # 호출 종류별 횟수 (캐시 포함, 평가 집계용)
LATENCY = collections.defaultdict(list)    # 모델별 HTTP 호출 한 번의 응답 시간(초). 캐시는 빠진다 (평가 집계용)
REFUSALS = collections.Counter()   # 모델별 거절(refusal) 답 수 (평가 집계용). OpenAI 전용: 거절 답은 OpenAI만 있다


def call(state: str, questions: dict, retries: int = 2, kind: str = "1차") -> dict:
    """default → 실패하면 fallback. 응답에 실제로 쓴 모델 키("model")를 붙인다. 둘 다 실패하면 JevError."""
    CALLS[kind] += 1
    names = [models()["default"]] + ([models()["fallback"]] if models().get("fallback") else [])
    for name in names:
        try:
            return {**_cached(name, state, questions, retries), "model": name}
        except JevError as e:
            err = e
    raise err


def _cached(name: str, state: str, questions: dict, retries: int) -> dict:
    """캐시(요청 내용 해시)에 있으면 그 응답 (usage는 비움: 비용 집계에서 빠지게), 없으면 호출 후 저장."""
    cfg = model_config(name)
    payload = {"model": cfg["model"], cfg["context_field"]: state, "questions": questions}
    path = os.path.join(CACHE_DIR, hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest() + ".json")
    if USE_CACHE and os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return {**json.load(f), "usage": {}}
    resp = _post(name, payload, retries)
    os.makedirs(CACHE_DIR, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(resp, f, ensure_ascii=False)
    return resp


def _post(name: str, payload: dict, retries: int) -> dict:
    cfg = model_config(name)
    key = api_key(name)
    auth = {"Authorization": f"Bearer {key}"} if cfg["auth"] == "bearer" else {cfg["auth"]: key}
    if cfg.get("format") == "openai":                           # OpenAI 전용: Jev 형식 요청 → OpenAI 형식
        payload = _to_openai(payload, cfg["context_field"])
    req = urllib.request.Request(cfg["endpoint"], data=json.dumps(payload).encode(), method="POST",
                                 headers={**auth, "Content-Type": "application/json"})
    # 재시도 2번: 최악 timeout_s × 3 + 대기 3초 (Jev 10초면 약 33초). 측정: 호출 한 번 최대 0.45초 (2026-11-25)
    # ponytail: 지수 백오프 최대 약 3초. 분당 토큰 한도(Gemini 무료 등급) 429는 못 버틸 수 있음 → 막히면 대기·재시도 늘리기
    for attempt in range(retries + 1):
        try:
            start = time.perf_counter()
            with urllib.request.urlopen(req, timeout=cfg["timeout_s"]) as r:
                resp = json.loads(r.read())
            LATENCY[name].append(time.perf_counter() - start)
            break
        except urllib.error.HTTPError as e:
            if e.code in RETRY_HTTP and attempt < retries:
                time.sleep(2 ** attempt)
                continue
            raise JevError(f"{name} HTTP {e.code}: {e.read()[:300].decode(errors='replace')}") from e
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:   # 연결 실패·타임아웃·빈 응답
            if attempt < retries:
                time.sleep(2 ** attempt)
                continue
            raise JevError(f"{name} 연결 실패·응답 오류: {e}") from e
    u = resp.get("usage", {})
    if "total_input_tokens" in u:                                # Gemini Decision → Jev 키로 통일
        resp["usage"] = {"input_tokens": u["total_input_tokens"], "output_tokens": u.get("total_output_tokens", 0)}
    if cfg.get("format") == "openai":                           # OpenAI 전용: OpenAI 형식 응답 → Jev 형식
        resp = _from_openai(name, resp)
    return resp


def _to_openai(payload: dict, context_field: str) -> dict:
    """(OpenAI 전용) Jev 요청 → OpenAI Decisions 요청. 질문 dict → name이 붙은 배열, 보기 criteria dict → choices 배열."""
    return {"model": payload["model"], "input": payload[context_field], "questions": [
        {"type": q["type"], "name": qid, "instructions": q["instructions"],
         "choices": [{"value": v, **({"description": d} if d else {})} for v, d in q["criteria"].items()]}
        for qid, q in payload["questions"].items()]}


def _from_openai(name: str, resp: dict) -> dict:
    """(OpenAI 전용) OpenAI Decisions 응답 → Jev 응답. 답·확률 배열 → dict, usage는 Jev 키 두 개만 (세부 칸이 dict라 합산이 안 된다).
    거절(refusal)은 그 질문만 HR_REVIEW:UNDECIDABLE (확신도 0, refusal 표시). 같은 요청의 다른 답은 그대로."""
    answers = {}
    for a in resp["answers"]:
        if a["type"] == "refusal":
            REFUSALS[name] += 1
            answers[a["name"]] = {"choice": "HR_REVIEW:UNDECIDABLE", "confidence": 0.0,
                                  "probabilities": {"HR_REVIEW:UNDECIDABLE": 0.0}, "refusal": True}
        else:
            answers[a["name"]] = {"choice": a["choice"], "confidence": a["confidence"],
                                  "probabilities": {p["value"]: p["probability"] for p in a["probabilities"]}}
    u = resp.get("usage", {})
    return {**resp, "answers": answers,
            "usage": {"input_tokens": u.get("input_tokens", 0), "output_tokens": u.get("output_tokens", 0)}}


def _result(m: dict, answer: dict, by: str, kind_answer: dict | None = None) -> dict:
    probs = sorted(answer["probabilities"].items(), key=lambda x: -x[1])[:3]
    name = lambda c: _by_id().get(c, {}).get("name", c)
    reason = f"{name(answer['choice'])} 선택 (확률 {probs[0][1]:.2f}"
    if len(probs) > 1 and probs[1][1] > 0:
        reason += f", 2순위 {name(probs[1][0])} {probs[1][1]:.2f}"
    reason += ")"
    if kind_answer:
        reason = f"종류 {kind_answer['choice']} → " + reason
    if answer.get("refusal"):                                   # OpenAI 전용: 거절 답 (_from_openai가 표시)
        reason = "모델 거절 → HR 검토"
    return {"mention_id": m["mention_id"], "type": m["type"], "decision": answer["choice"], "by": by,
            "confidence": answer["confidence"], "probabilities": dict(probs), "reason": reason}


def _failed(m: dict, e: Exception) -> dict:
    return {"mention_id": m["mention_id"], "type": m["type"], "decision": "HR_REVIEW:UNDECIDABLE", "by": "error",
            "confidence": 0.0, "probabilities": {}, "reason": f"판정 모델 호출 실패 → HR 검토: {str(e)[:200]}"}


def _client_conflict(results: list[dict], mentions: list[dict]):
    """모델이 고른 고객사가 프로젝트명 속 고객사와 다르고, 같은 행 다른 고객사에도 그 고객사가 없으면
    HR_REVIEW:UNDECIDABLE (계약 주체만 적힌 행 등). 규칙의 충돌 검사와 같은 기준이지만,
    두 고객사가 같이 적힌 행((주)에스케이 + 최종 고객)은 그대로 둔다. #44 위험 오류 13건 중 10건."""
    clients = {m["mention_id"]: m for m in mentions if m["type"] == "CLIENT"}
    if not clients:
        return
    named = clients_in_name(next(iter(clients.values()))["context"].get("project"))
    row = {r["decision"] for r in results if r["mention_id"] in clients}
    if not named or named & row:
        return
    for r in results:
        if r["mention_id"] in clients and r["by"] != "rule" and r["decision"] not in LABELS:
            r.update(decision="HR_REVIEW:UNDECIDABLE", reason=f"프로젝트명 고객사와 다름 → HR 검토 ({r['reason']})")


def _year_conflict(results: list[dict], mentions: list[dict]):
    """이름 속 연도가 수행 기간과 2년 이상 차이나는데 모델이 프로젝트를 고르면 HR_REVIEW:UNDECIDABLE (정책: 동일성 근거 충돌)."""
    ms = {m["mention_id"]: m for m in mentions if m["type"] == "PROJECT"}
    for r in results:
        m = ms.get(r["mention_id"])
        if m and r["by"] != "rule" and r["decision"] not in LABELS and year_conflict(m):
            r.update(decision="HR_REVIEW:UNDECIDABLE", reason=f"이름 속 연도 {m['attrs']['year']}가 수행 기간과 2년 이상 차이 → HR 검토 ({r['reason']})")


NEIGHBOR_MAX = 5


def neighbors(profile_mentions: list[dict], row_id: str) -> list[str]:
    """같은 프로필의 다른 프로젝트 행 중 기간이 겹치거나 고객사 칸이 같은 행의 프로젝트명 (인접 행 문맥)."""
    rows = {m["row_id"]: m["context"] for m in profile_mentions if m["type"] == "PROJECT"}
    me = rows.get(row_id)
    if not me:
        return []
    overlap = lambda a, b: bool(a.get("start") and b.get("start")) and \
        a["start"][:7] <= (b.get("end") or "9999")[:7] and b["start"][:7] <= (a.get("end") or "9999")[:7]
    same = lambda a, b: bool(set(a.get("clients") or []) & set(b.get("clients") or []))
    return [c["project"] for r, c in rows.items() if r != row_id and (overlap(me, c) or same(me, c))][:NEIGHBOR_MAX]


def _from_alias(m: dict, e: dict) -> dict:
    return {"mention_id": m["mention_id"], "type": m["type"], "decision": e["decision"], "by": "alias", "confidence": e["confidence"],
            "probabilities": {}, "reason": f"별칭: {e['source']} 판정 ({e['decided_at']})"}


def judge_row(mentions: list[dict], near: list[str] | None = None, use_alias: bool = True,
              reuse: bool = True) -> tuple[list[dict], dict]:
    """같은 행의 mention들 → 판정 결과 (결과, 토큰 사용량). 규칙·별칭으로 끝나는 건 Jev를 부르지 않는다.
    near: 인접 행 프로젝트명 (neighbors()), state 끝에 붙인다.
    use_alias=False: 별칭을 읽지도 쓰지도 않는다 (평가용, 외운 답 방지).
    reuse=False: 다른 행의 Jev 답을 쓰지도 퍼뜨리지도 않는다 (챗봇: 질문마다 따로, 실행 순서와 무관한 결과)."""
    results, usage = _judge(mentions, near, use_alias, reuse and REUSE)
    if use_alias:
        ms = {m["mention_id"]: m for m in mentions}
        for r in results:
            if r["by"] not in ("rule", "alias", "error"):
                alias.save(ms[r["mention_id"]], r["decision"], r["by"], r["confidence"])
    return results, usage


# 같은 실행 안에서 Jev 답 재사용 (문맥이 판정에 안 쓰이는 유형: 개발용 200건에서 같은 표기는 행이 달라도 같은 ID).
# 정답이 아니라 모델이 방금 낸 답을 다시 쓴다. 고객사·팀·프로젝트·스킬셋·보유기술은 같은 행 문맥에 따라 답이 달라 제외
# #70 비교: 호출 10,199 → 5,793, 위험 오류 4 → 2. 먼저 끝난 행의 답을 쓰므로 실행마다 결과가 조금 다를 수 있다
# ponytail: 프로세스 전역 dict. 오래 도는 서버에서는 표준 목록이 바뀌면 비워야 한다 (_reused.clear())
REUSE = True
REUSE_TYPES = ("SKILL", "ROLE", "JOB", "JOB_GRADE", "DOMAIN", "CERT_NAME")
_reused: dict[tuple[str, str], dict] = {}
_reuse_lock = threading.Lock()


def _reuse_key(m: dict, reuse: bool) -> tuple[str, str] | None:
    return (m["type"], m["key"]) if reuse and m["type"] in REUSE_TYPES else None


def _judge(mentions: list[dict], near: list[str] | None, use_alias: bool, reuse: bool) -> tuple[list[dict], dict]:
    results, usage = _judge_calls(mentions, near, use_alias, reuse)
    if reuse:
        ms = {m["mention_id"]: m for m in mentions}
        with _reuse_lock:
            for r in results:
                k = _reuse_key(ms[r["mention_id"]], reuse)
                # EXCLUDED는 사람이 안 보므로 퍼뜨리지 않는다 (틀린 EXCLUDED 하나가 같은 표기 전체로 번짐: NugGet 2 → 12건)
                if k and r["by"] not in ("rule", "alias", "error") and r["decision"] != "EXCLUDED":
                    _reused.setdefault(k, r)
    return results, usage


def _judge_calls(mentions: list[dict], near: list[str] | None, use_alias: bool, reuse: bool) -> tuple[list[dict], dict]:
    usage = collections.Counter()
    results, pending, skills = [], {}, {}
    for i, m in enumerate(mentions):
        a = alias.lookup(m) if use_alias else None
        if a and a["source"] == "hr":
            results.append(_from_alias(m, a))
            continue
        k = _reuse_key(m, reuse)
        if k and k in _reused:
            prev = _reused[k]
            results.append({**prev, "mention_id": m["mention_id"], "by": prev["by"], "reused": True,
                            "reason": "같은 표기 재사용: " + prev["reason"]})
            continue
        r = resolve(m)
        if r["decision"] is not None:
            results.append({"mention_id": m["mention_id"], "type": m["type"], "decision": r["decision"], "by": "rule",
                            "confidence": 1.0, "probabilities": {}, "reason": f"규칙: {r['rule']}"})
        elif a:
            results.append(_from_alias(m, a))
        elif m["type"] == "SKILL":
            skills[f"q{i}"] = (m, r["candidates"])
        else:
            pending[f"q{i}"] = (m, r["candidates"])
    if not pending and not skills:
        return results, usage

    state = state_text(mentions[0]["context"])
    if near:
        state += " / 같은 사람의 인접 행 프로젝트: " + "; ".join(near)
    # 1차: 기술 외 판정 + 기술 종류
    questions = {q: item_question(m, [c for c, _ in cands]) for q, (m, cands) in pending.items()}
    questions.update({q: kind_question(m) for q, (m, _) in skills.items()})
    if T1_SPLIT:
        questions.update({f"{q}_t1": t1_question(m) for q, (m, _) in skills.items()})
    try:
        resp = call(state, questions, kind="1차")
    except JevError as e:
        return results + [_failed(m, e) for m, _ in [*pending.values(), *skills.values()]], usage
    usage.update(resp.get("usage", {}))
    answers, by = resp["answers"], resp["model"]
    results += [_result(m, answers[q], by) for q, (m, _) in pending.items()]
    _client_conflict(results, mentions)
    _year_conflict(results, mentions)

    # 2차: 기술 — 확률 상위 종류의 기술 + 글자 유사 후보
    second, kinds, not_skill = {}, {}, {}
    for q, (m, cands) in skills.items():
        a = answers[q]
        t1 = answers.get(f"{q}_t1")
        if t1 and t1["choice"] == "NOT_SKILL" and t1["confidence"] >= T1_MIN:
            if not T1_SECOND_OPINION:
                results.append(_result(m, {**t1, "choice": "EXCLUDED"}, by))
                continue
            not_skill[q] = t1                  # 바로 빼지 않고 2차에서 한 번 더 확인
        if a["choice"] in LABELS:
            results.append(_result(m, a, by))
            continue
        top = [k for k, _ in sorted(a["probabilities"].items(), key=lambda x: -x[1]) if k in skill_kinds()][:KIND_TOP]
        ids = list(dict.fromkeys([c for c, _ in cands] + [i for k in top for i in skill_kinds()[k]]))
        second[q], kinds[q] = item_question(m, ids), a
    if second:
        try:
            resp = call(state, second, kind="2차")
        except JevError as e:
            return results + [_failed(skills[q][0], e) for q in second], usage
        usage.update(resp.get("usage", {}))
        for q in second:
            m, ans = skills[q][0], resp["answers"][q]
            if q not in not_skill:
                results.append(_result(m, ans, resp["model"], kinds[q]))
            elif ans["choice"] in LABELS:               # 2차도 특정 기술을 못 고름 → T1대로 EXCLUDED
                results.append(_result(m, {**not_skill[q], "choice": "EXCLUDED"}, by))
            else:                                       # T1은 기술 아님, 2차는 특정 기술 → 엇갈림, 사람이 본다
                r = _result(m, ans, resp["model"], kinds[q])
                r.update(decision="HR_REVIEW:UNDECIDABLE",
                         reason=f"T1 기술 아님 {not_skill[q]['confidence']:.2f} ↔ 2차 {r['reason']} → HR 검토")
                results.append(r)
    return results, usage
