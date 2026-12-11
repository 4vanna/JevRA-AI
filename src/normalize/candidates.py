"""Jev 판정 전 단계: 호출 전 규칙 + 후보 찾기

mention 하나 → {"decision": 표준 ID·라벨 또는 None, "rule": 적용 규칙, "candidates": [(ID, 점수), ...]}
  decision이 있으면 규칙으로 끝 (Jev 호출 X), None이면 candidates를 Jev에 넘긴다.

후보 섹션·키 비교 칸은 config/entity_types.yml을 따른다.
키는 전처리와 같은 함수로 만든다 (고객사는 법인 표기 제거, 기술은 버전 제거, 나머지는 make_key).
"""
from __future__ import annotations

import collections
import functools
import os
import re

import yaml

from src.preprocess.preprocess import _standard, make_key, preprocess_client, preprocess_skill  # noqa: E402

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
OWN_CLIENT_NAME = "SK AX"   # 자사 고객사 이름 (ID는 표준 목록에서 찾는다: BE가 ID를 다르게 매겨도 맞게)
TOP_N = 10
# 목록이 이보다 작으면 전체를 후보로 넘긴다 (직무등급 5·직무 8·도메인 10·역할 23·스킬셋 25·고객사 80·자격 103·보유기술 162).
# 한영·약어 표기(파이썬 → Python, HRDK → 한국산업인력공단)는 글자 유사도로 못 찾아서 Jev가 전체에서 고르게 한다.
# ponytail: 팀(209)·기술(530)·프로젝트(2,560)는 상위 N개만, 질문 길이가 문제되면 기준을 낮춘다
FULL_LIST_MAX = 170

@functools.lru_cache(maxsize=None)
def own_client() -> str | None:
    """자사 고객사 ID (표준 목록에서 이름으로). 표준 갱신 때 비운다 (standards.clear_caches)"""
    return next((c["id"] for c in _standard().get("client") or [] if c.get("name") == OWN_CLIENT_NAME), None)


# 유형별 키 함수 (mention.key와 같은 방식이어야 완전 일치를 볼 수 있다)
KEY_FN = {
    "CLIENT": lambda v: preprocess_client(v)["key"],
    "SKILL": lambda v: preprocess_skill(v)["key"],
}


def key_of(kind: str, value: str) -> str:
    return KEY_FN.get(kind, make_key)(value)


@functools.lru_cache(maxsize=None)
def entity_types() -> dict:
    with open(os.path.join(ROOT, "config", "entity_types.yml"), encoding="utf-8") as f:
        return yaml.safe_load(f)["types"]


# ---------------------------------------------------------------------------
# 후보 색인: 유형별로 (키 → ID들), (글자 2개 묶음 → ID들)
# ---------------------------------------------------------------------------

def bigrams(key: str) -> set[str]:
    return {key[i:i + 2] for i in range(len(key) - 1)} or {key}


class Index:
    def __init__(self, kind: str):
        spec = entity_types()[kind]
        self.kind = kind
        self.exact: dict[str, set[str]] = collections.defaultdict(set)
        self.grams: dict[str, set[str]] = collections.defaultdict(set)
        self.keys: dict[str, set[str]] = collections.defaultdict(set)    # ID → 키들 (이름·법인명·약칭)
        for item in _standard()[spec["candidates"]]:
            for f in spec["match_fields"]:
                for v in item.get(f) if isinstance(item.get(f), list) else [item.get(f)]:   # 목록 칸(korean_names)은 하나씩
                    k = key_of(kind, v) if v else ""
                    if k:
                        self.exact[k].add(item["id"])
                        self.keys[item["id"]].add(k)
                        for g in bigrams(k):
                            self.grams[g].add(item["id"])

    def search(self, key: str, allowed: set[str] | None = None, n: int = TOP_N) -> list[tuple[str, float]]:
        """글자 2개 묶음 겹침(Dice) 점수순. 목록이 작으면 전체, 크면 상위 n개. allowed가 있으면 그 안에서만."""
        full = len(self.keys) <= FULL_LIST_MAX
        if not key and not full:
            return []
        q = bigrams(key) if key else set()
        hits = collections.Counter(i for g in q for i in self.grams.get(g, ()))
        if full:                                     # 안 겹친 항목도 점수 0으로 포함
            hits.update({cid: 0 for cid in self.keys})
            n = len(self.keys)
        scored = []
        ranked = sorted(hits.items(), key=lambda x: (-x[1], x[0]))     # 동점은 ID순 (실행마다 같은 순서 → 같은 질문·캐시 적중)
        if allowed is not None:                      # 자르기 전에 거른다 (흔한 글자 묶음이 많은 이름은 같은 고객사 후보가 n*20위 밖일 수 있음)
            ranked = [x for x in ranked if x[0] in allowed]
        for cid, _ in ranked[: n if full else n * 20]:
            best = max(2 * len(q & bigrams(k)) / (len(q) + len(bigrams(k))) for k in self.keys[cid]) if q else 0.0
            scored.append((cid, round(best, 3)))
        return sorted(scored, key=lambda x: (-x[1], x[0]))[:n]


@functools.lru_cache(maxsize=None)
def index(kind: str) -> Index:
    return Index(kind)


@functools.lru_cache(maxsize=None)
def _rows(kind: str) -> dict[str, dict]:
    """유형별 표준 행 {ID: 행}. 유형마다 한 번만 만든다 (표준 갱신 때 비움)"""
    return {x["id"]: x for x in _standard()[entity_types()[kind]["candidates"]]}


def record(kind: str, cid: str) -> dict:
    return _rows(kind)[cid]


@functools.lru_cache(maxsize=None)
def project_clients() -> dict[str, set[str]]:
    out = collections.defaultdict(set)
    for r in _standard()["project_client"]:
        out[r["project_id"]].add(r["client_id"])
    return out


@functools.lru_cache(maxsize=None)
def client_names() -> list[tuple[str, str]]:
    """프로젝트명 속 고객사 찾기용 (키, ID). 긴 이름부터."""
    names = {(key_of("CLIENT", c[f]), c["id"]) for c in _standard()["client"]
             for f in ("name", "english_abbreviation") if c.get(f)}
    return sorted((k, i) for k, i in names if len(k) >= 2)


@functools.lru_cache(maxsize=None)
def _name_pattern(key: str) -> re.Pattern:
    """키 글자 사이 공백 허용 (`sk hynix` = `skhynix`), 영문으로 시작·끝나면 앞뒤에 영문이 붙으면 안 된다."""
    body = " ?".join(map(re.escape, key))
    head = r"(?<![a-z])" if key[0].isascii() and key[0].isalpha() else ""
    tail = r"(?![a-z])" if key[-1].isascii() and key[-1].isalpha() else ""
    return re.compile(head + body + tail)


def clients_in_name(project: str | None) -> set[str]:
    """프로젝트명에 들어 있는 고객사 ID. 겹치면 긴 이름만 (`SK텔레콤` 안의 `SK`는 버림).
    영문 끝은 단어 경계를 본다: `SKHy`·`SKP` 속 `SK`는 SK가 아니다. (`SK ERP`·`SK텔레콤`은 SK)"""
    if not project:
        return set()
    text = " ".join(make_key(w) for w in re.split(r"[\s_]+", project))   # 단어 사이 공백은 남겨 경계로 쓴다
    spans = [(m.start(), m.end(), i) for k, i in client_names() for m in re.finditer(_name_pattern(k), text)]
    keep = [s for s in spans if not any(o[0] <= s[0] and s[1] <= o[1] and (o[1] - o[0]) > (s[1] - s[0]) for o in spans)]
    return {i for _, _, i in keep}


def row_client_ids(names: list[str]) -> set[str]:
    """같은 행 고객사 칸 → 키가 정확히 같은 고객사 ID (프로젝트 후보 좁히기용)."""
    return {i for n in names for i in index("CLIENT").exact.get(key_of("CLIENT", n), ())}


# ---------------------------------------------------------------------------
# 규칙 + 후보
# ---------------------------------------------------------------------------

def resolve(m: dict) -> dict:
    kind, key, ctx = m["type"], m["key"], m["context"]
    idx = index(kind)
    exact = idx.exact.get(key, set())
    allowed = None

    if kind == "PROJECT":
        clients = row_client_ids(ctx.get("clients") or [])
        if clients and not year_conflict(m):
            allowed = {p for p, cs in project_clients().items() if cs & clients}
            hit = exact & allowed
            if len(hit) == 1:
                return _done(hit, "이름+고객사 일치")

    elif kind == "CLIENT":
        named = clients_in_name(ctx.get("project"))
        def conflict(cid):
            return bool(named) and cid not in named      # 프로젝트명 속 고객사와 다름
        own = own_client()
        if own and exact == {own} and not conflict(own):
            return {"decision": "EXCLUDED", "rule": "자사", "candidates": []}
        if len(exact) == 1 and not conflict(next(iter(exact))):
            return _done(exact, "키 일치")

    elif kind == "ROLE":
        core = m["attrs"].get("role_core")
        core_ids = idx.exact.get(make_key(core), set()) if core else set()
        if len(core_ids) == 1:
            return _done(core_ids, "역할 핵심어")
        if len(exact) == 1:
            return _done(exact, "키 일치")

    elif kind == "TEAM":             # 키가 같은 팀 여러 개 → 발령 시작 연도가 사용 연도 안인 것만
        year = int(ctx["start"][:4]) if ctx.get("start") else None
        def valid(t):                # 시작 연도가 비면 처음부터, 끝 연도가 비면 지금까지
            r = record(kind, t)
            return bool(year) and (r.get("from_year") or 0) <= year <= (r.get("to_year") or 9999)
        hit = {t for t in exact if valid(t)}
        if len(hit) == 1:
            return _done(hit, "키+사용 연도 일치")
        # 정책: 조직 단위가 빠진 이름은 후보가 하나면 그 팀 (단위·`제N` 빼고 같고, 발령 연도에 쓰인 팀이 하나)
        hit = {t for t in team_bases().get(team_base(key), ()) if valid(t)}
        if not exact and len(hit) == 1:
            return _done(hit, "조직 단위 뺀 이름+사용 연도 일치")

    elif kind == "MEMBER_SKILL":     # 같은 이름이 두 분류에 → 같은 행 분류로, 분류가 없으면(템플릿·폼) 대표 ID 하나
        cat = make_key(ctx.get("category") or "")
        if len(exact) > 1 and not cat:
            return _done({min(exact)}, "키 일치 (분류 없음 → 같은 이름 대표 ID)")
        hit = exact if len(exact) == 1 else {s for s in exact if make_key(record(kind, s)["category"]) == cat}
        if len(hit) == 1:
            return _done(hit, "키 일치" if len(exact) == 1 else "키+분류 일치")

    elif kind == "SKILLSET":         # 같은 행 직무가 다른 직무로 확정되면 규칙으로 끝내지 않는다
        jobs = index("JOB").exact.get(make_key(ctx.get("job") or ""), set())
        if len(exact) == 1 and (len(jobs) != 1 or record(kind, next(iter(exact)))["job_id"] in jobs):
            return _done(exact, "키 일치")

    elif len(exact) == 1:            # SKILL, CERT_NAME, DOMAIN, JOB, JOB_GRADE
        return _done(exact, "키 일치")

    candidates = idx.search(key, allowed) or (idx.search(key) if allowed is not None else [])
    return {"decision": None, "rule": None, "candidates": candidates}


TEAM_UNIT = r"(팀|그룹|담당|unit)$"      # 표준 팀 이름 끝말 (Unit은 make_key로 소문자)


def team_base(key: str) -> str:
    return re.sub(TEAM_UNIT, "", re.sub(r"제(?=\d)", "", key))


@functools.lru_cache(maxsize=None)
def team_bases() -> dict[str, frozenset[str]]:
    out = collections.defaultdict(set)
    for t in _standard()["team"]:
        out[team_base(make_key(t["name"]))].add(t["id"])
    return {k: frozenset(v) for k, v in out.items()}


def year_conflict(m: dict) -> bool:
    """이름 속 연도가 수행 기간과 2년 이상 차이남 (1년 차이는 허용) → 동일성 근거 충돌.
    규칙으로 확정하지 않고, Jev가 프로젝트를 골라도 HR 판단 불가로 보낸다 (judge._year_conflict).
    개발용 200건: 2년 이상 차이 25건 중 23건이 정답 판단 불가, 2건은 2년 늦은 실적·정산 사업 (HR로 가도 안전)."""
    year, start, end = m["attrs"].get("year"), m["context"].get("start"), m["context"].get("end")
    if not year or not start:
        return False
    lo, hi = int(start[:4]), int((end or start)[:4]) if not m["context"].get("ongoing") else 9999
    return not lo - 1 <= year <= hi + 1


def _done(ids: set[str], rule: str) -> dict:
    cid = next(iter(ids))
    return {"decision": cid, "rule": rule, "candidates": [(cid, 1.0)]}
