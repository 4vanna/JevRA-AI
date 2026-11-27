"""표준 목록 갱신: BE DB가 원본, AI는 가져와서 쓴다 (BE 요청 5, 2026-11-26)

    BE_STANDARDS_URL     BE의 표준 목록 내보내기 주소. GET → {"version": "...", "standard": {"client": [...], "project": [...], ...}}
                         standard는 config/standard.yml과 같은 모양 (같은 표·칸 이름, 전체 목록)
    BE_STANDARDS_TOKEN   (있으면) Authorization: Bearer <값>

서버가 시작할 때 한 번, BE가 POST /api/v1/standards/refresh로 알릴 때마다 가져온다.
주소가 없거나 가져오기에 실패하면 지금 쓰는 목록을 그대로 둔다 (처음에는 저장소 config/standard.yml).
받은 목록은 out/standard/standard.json에 쓰고 STANDARD_PATH를 그 파일로 바꾼 뒤, 표준 목록에서 만든 캐시를 모두 비운다.
"""
from __future__ import annotations

import functools
import json
import os
import sys
import urllib.request

import preprocess

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
RUNTIME_PATH = os.path.join(ROOT, "out", "standard", "standard.json")
VERSION = "repo"            # 지금 쓰는 표준 목록 버전 (BE가 준 version, 저장소 파일이면 "repo")
# 표준 목록에서 만든 캐시가 있는 모듈 (이름으로 찾아 불러온 것만 비운다)
CACHED = ("preprocess", "candidates", "judge", "alias", "decide", "query")
TIMEOUT_S = 30


class StandardsError(RuntimeError):
    """가져오기 실패(code=FETCH_FAILED) 또는 모양이 틀림(code=INVALID). 지금 쓰는 목록은 그대로"""
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def fetch(url: str | None = None) -> dict:
    url = url or os.environ.get("BE_STANDARDS_URL")
    if not url:
        raise StandardsError("NOT_CONFIGURED", "BE_STANDARDS_URL 없음")
    token = os.environ.get("BE_STANDARDS_TOKEN")
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"} if token else {})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
            return json.loads(r.read())
    except (OSError, ValueError) as e:            # 연결 실패·HTTP 오류·JSON 아님
        raise StandardsError("FETCH_FAILED", f"표준 목록을 가져오지 못함: {e}") from e


ERD_TABLES = {"certification_master": "certification", "member_skill_catalog": "member_skill"}   # BE ERD 표 이름 → AI 표 이름


def from_erd(std: dict) -> dict:
    """BE가 ERD 테이블·칸 이름 그대로 보낸 목록을 AI 이름으로 맞춘다 (AI 이름으로 온 목록은 그대로).
    보유기술: skill_name → name, tech_category_id → category(분류 이름) / 프로젝트: contract_start_month·end_month → start_date·end_date"""
    for erd, ai in ERD_TABLES.items():
        if erd in std and ai not in std:
            std[ai] = std.pop(erd)
    category = {t["id"]: t.get("category") or t.get("name") for t in std.get("tech_category") or [] if isinstance(t, dict)}
    for m in std.get("member_skill") or []:
        if isinstance(m, dict):
            if m.get("skill_name"):
                m.setdefault("name", m["skill_name"])
            if m.get("tech_category_id"):
                m.setdefault("category", category.get(m["tech_category_id"]))
    for p in std.get("project") or []:
        if isinstance(p, dict):
            p.setdefault("start_date", p.get("contract_start_month"))
            p.setdefault("end_date", p.get("contract_end_month"))
    return std


def apply(data: dict) -> dict:
    """{"version", "standard"} → 새 목록으로 바꾸고 {version, counts}. 지금 목록의 표가 하나라도 빠졌거나 비면 바꾸지 않는다.
    standard.entity_alias(ERD 별칭 표)가 있으면 BE 별칭으로 AI 별칭을 맞춘다 (BE가 원본, alias.py)."""
    global VERSION
    std = data.get("standard") if isinstance(data, dict) else None
    if not isinstance(std, dict):
        raise StandardsError("INVALID", "standard 없음")
    std = from_erd(std)
    aliases = std.pop("entity_alias", None)
    need = [k for k, v in preprocess._standard().items() if isinstance(v, list) and v]
    missing = [k for k in need if not isinstance(std.get(k), list) or not std[k]]
    if missing:
        raise StandardsError("INVALID", f"빠졌거나 빈 표: {', '.join(missing)}")
    bad = [k for k in need if any(not isinstance(x, dict) or not x.get("id") and k not in ("project_domain", "project_client")
                                  for x in std[k])]
    if bad:
        raise StandardsError("INVALID", f"id 없는 항목이 있는 표: {', '.join(bad)}")
    os.makedirs(os.path.dirname(RUNTIME_PATH), exist_ok=True)
    tmp = RUNTIME_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(std, f, ensure_ascii=False)       # JSON은 YAML로도 읽힌다 (preprocess._standard가 그대로 읽음)
    os.replace(tmp, RUNTIME_PATH)
    preprocess.STANDARD_PATH = RUNTIME_PATH
    if isinstance(aliases, list):
        import alias                                 # normalize 경로가 sys.path에 있을 때만 (main·테스트)
        alias.set_be_aliases(aliases)
    clear_caches()
    VERSION = str(data.get("version") or "unknown")
    counts = {k: len(v) for k, v in std.items() if isinstance(v, list)}
    if isinstance(aliases, list):
        counts["entity_alias"] = len(aliases)
    return {"version": VERSION, "counts": counts}


def clear_caches() -> None:
    """표준 목록에서 만든 캐시를 모두 비운다 (후보 색인, ID 목록, 별칭 표, 같은 표기 재사용 답 등).
    ponytail: 갱신 중에 들어온 요청은 옛 목록과 새 목록이 섞일 수 있다. 갱신이 드물어 잠금은 두지 않음"""
    for name in CACHED:
        mod = sys.modules.get(name)
        for v in vars(mod).values() if mod else ():
            if isinstance(v, functools._lru_cache_wrapper):
                v.cache_clear()
    judge = sys.modules.get("judge")
    if judge:
        judge._reused.clear()
