"""Jev 판정: 규칙으로 못 끝낸 mention을 Jev(TypeSafe AI)의 choice 질문으로 판정한다.

요청 하나 = 원문 행 하나 (state = 행 문맥, questions = 그 행의 mention들)
보기 = 후보(candidates.py) + EXCLUDED · HR_REVIEW 라벨 (질문당 255개 이하)
기술은 standard가 530개라 2단계: 종류(15개) 고르기 → 그 종류 기술 + 글자 유사 후보 중 고르기

호출: 캐시(out/cache/judge/) → default 모델 → 실패 시 fallback 모델 (config/models.yml)
      → 그래도 실패하면 그 호출의 mention은 HR_REVIEW:UNDECIDABLE (by: "error")

결과 (mention 하나):
    {"mention_id", "decision", "by": "rule" | 모델 키("jev" 등) | "error", "confidence", "probabilities"(상위 3), "reason"}
"""
from __future__ import annotations

import collections
import functools
import hashlib
import json
import os
import time
import urllib.error
import urllib.request

import yaml

from candidates import ROOT, _standard, entity_types, index, resolve

LABELS = ("EXCLUDED", "HR_REVIEW:UNDECIDABLE", "HR_REVIEW:NEW")
MAX_OPTIONS = 255
CACHE_DIR = os.path.join(ROOT, "out", "cache", "judge")   # 같은 요청은 다시 호출하지 않는다
USE_CACHE = True        # 재현성 시험(같은 질문 두 번 호출)에서만 끈다
TYPE_NAMES = {"PROJECT": "프로젝트", "CLIENT": "고객사", "ROLE": "역할", "SKILL": "기술",
              "CERT_NAME": "자격증", "CERT_ISSUER": "자격증 발급기관"}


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


@functools.lru_cache(maxsize=None)
def api_key(model: str | None = None) -> str:
    """환경 변수 → 없으면 저장소 루트 .env에서 읽는다."""
    name = model_config(model)["api_key_env"]
    if os.environ.get(name):
        return os.environ[name]
    path = os.path.join(ROOT, ".env")
    if USE_CACHE and os.path.exists(path):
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
    return {x["id"]: x for s in ("project", "client", "skill", "role", "certification", "cert_issuer", "domain")
            for x in _standard()[s] if isinstance(x, dict) and "id" in x}


@functools.lru_cache(maxsize=None)
def _cert_types() -> dict:
    return {x["id"]: x["name"] for x in _standard()["cert_type"]}


def describe(kind: str, cid: str) -> str:
    item = _by_id()[cid]
    parts = []
    for f in entity_types()[kind]["candidate_fields"]:
        v = item.get(f)
        if v in (None, "", []):
            continue
        if f.endswith("_id"):
            v = _cert_types().get(v) or _by_id().get(v, {}).get("name", v)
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
             "cert_type": "자격 구분", "acquired": "취득일", "name": "자격명", "issuer": "발급기관"}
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


def item_question(m: dict, candidate_ids: list[str]) -> dict:
    return {"type": "choice", "instructions": instructions(m), "criteria": options(m["type"], candidate_ids)}


# ---------------------------------------------------------------------------
# 호출
# ---------------------------------------------------------------------------

RETRY_HTTP = (429, 500, 502, 503, 504)     # 제한 초과·서버 오류만 재시도 (400 안전 필터 등은 바로 실패)


def call(state: str, questions: dict, retries: int = 4) -> dict:
    """default → 실패하면 fallback. 응답에 실제로 쓴 모델 키("model")를 붙인다. 둘 다 실패하면 JevError."""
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
    req = urllib.request.Request(cfg["endpoint"], data=json.dumps(payload).encode(), method="POST",
                                 headers={**auth, "Content-Type": "application/json"})
    # ponytail: 지수 백오프 최대 약 15초. 분당 토큰 한도(Gemini 무료 등급) 429는 못 버틸 수 있음 → 막히면 대기 늘리기
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=cfg["timeout_s"]) as r:
                resp = json.loads(r.read())
            break
        except urllib.error.HTTPError as e:
            if e.code in RETRY_HTTP and attempt < retries:
                time.sleep(2 ** attempt)
                continue
            raise JevError(f"{name} HTTP {e.code}: {e.read()[:300].decode(errors='replace')}") from e
        except (urllib.error.URLError, TimeoutError) as e:      # 연결 실패·타임아웃
            if attempt < retries:
                time.sleep(2 ** attempt)
                continue
            raise JevError(f"{name} 연결 실패: {e}") from e
    u = resp.get("usage", {})
    if "total_input_tokens" in u:                                # Gemini Decision → Jev 키로 통일
        resp["usage"] = {"input_tokens": u["total_input_tokens"], "output_tokens": u.get("total_output_tokens", 0)}
    return resp


def _result(m: dict, answer: dict, by: str, kind_answer: dict | None = None) -> dict:
    probs = sorted(answer["probabilities"].items(), key=lambda x: -x[1])[:3]
    name = lambda c: _by_id().get(c, {}).get("name", c)
    reason = f"{name(answer['choice'])} 선택 (확률 {probs[0][1]:.2f}"
    if len(probs) > 1 and probs[1][1] > 0:
        reason += f", 2순위 {name(probs[1][0])} {probs[1][1]:.2f}"
    reason += ")"
    if kind_answer:
        reason = f"종류 {kind_answer['choice']} → " + reason
    return {"mention_id": m["mention_id"], "decision": answer["choice"], "by": by,
            "confidence": answer["confidence"], "probabilities": dict(probs), "reason": reason}


def _failed(m: dict, e: Exception) -> dict:
    return {"mention_id": m["mention_id"], "decision": "HR_REVIEW:UNDECIDABLE", "by": "error",
            "confidence": 0.0, "probabilities": {}, "reason": f"판정 모델 호출 실패 → HR 검토: {str(e)[:200]}"}


def judge_row(mentions: list[dict]) -> tuple[list[dict], dict]:
    """같은 행의 mention들 → 판정 결과. 규칙으로 끝나는 건 Jev를 부르지 않는다. (결과, 토큰 사용량)"""
    usage = collections.Counter()
    results, pending, skills = [], {}, {}
    for i, m in enumerate(mentions):
        r = resolve(m)
        if r["decision"] is not None:
            results.append({"mention_id": m["mention_id"], "decision": r["decision"], "by": "rule",
                            "confidence": 1.0, "probabilities": {}, "reason": f"규칙: {r['rule']}"})
        elif m["type"] == "SKILL":
            skills[f"q{i}"] = (m, r["candidates"])
        else:
            pending[f"q{i}"] = (m, r["candidates"])
    if not pending and not skills:
        return results, usage

    state = state_text(mentions[0]["context"])
    # 1차: 기술 외 판정 + 기술 종류
    questions = {q: item_question(m, [c for c, _ in cands]) for q, (m, cands) in pending.items()}
    questions.update({q: kind_question(m) for q, (m, _) in skills.items()})
    try:
        resp = call(state, questions)
    except JevError as e:
        return results + [_failed(m, e) for m, _ in [*pending.values(), *skills.values()]], usage
    usage.update(resp.get("usage", {}))
    answers, by = resp["answers"], resp["model"]
    results += [_result(m, answers[q], by) for q, (m, _) in pending.items()]

    # 2차: 기술 — 확률 상위 종류의 기술 + 글자 유사 후보
    second, kinds = {}, {}
    for q, (m, cands) in skills.items():
        a = answers[q]
        if a["choice"] in LABELS:
            results.append(_result(m, a, by))
            continue
        top = [k for k, _ in sorted(a["probabilities"].items(), key=lambda x: -x[1]) if k in skill_kinds()][:KIND_TOP]
        ids = list(dict.fromkeys([c for c, _ in cands] + [i for k in top for i in skill_kinds()[k]]))
        second[q], kinds[q] = item_question(m, ids), a
    if second:
        try:
            resp = call(state, second)
        except JevError as e:
            return results + [_failed(skills[q][0], e) for q in second], usage
        usage.update(resp.get("usage", {}))
        results += [_result(skills[q][0], resp["answers"][q], resp["model"], kinds[q]) for q in second]
    return results, usage
