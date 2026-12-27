"""표준 목록 갱신: BE DB가 원본, AI는 backend.standards()로 가져와 적용한다 (BE 요청 5, 2026-11-26)

    BE_STANDARDS_URL     BE의 표준 목록 내보내기 주소. GET → {"version": "...", "standard": {"client": [...], "project": [...], ...}}
                         standard는 config/standard.yml과 같은 모양 (같은 표·칸 이름, 전체 목록)
    BE_STANDARDS_TOKEN   (있으면) Authorization: Bearer <값>

서버가 시작할 때 한 번, BE가 POST /api/v1/standards/refresh로 알릴 때마다 가져온다 (호출은 src/chatbot/backend.py).
시작 때 마지막 저장본의 표준·별칭·버전을 먼저 복원한다. 주소가 없거나 가져오기에 실패하면 지금 쓰는 목록을 그대로 둔다.
받은 목록은 out/standard/standard.json에 쓰고 STANDARD_PATH를 그 파일로 바꾼 뒤, 표준 목록에서 만든 캐시를 모두 비운다.
"""
from __future__ import annotations

import copy
import functools
import json
import os
import sys

from src.normalize import alias
from src.preprocess import preprocess
from src.preprocess.json_store import write_json_files

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
RUNTIME_PATH = os.path.join(ROOT, "out", "standard", "standard.json")
VERSION = "repo"            # 지금 쓰는 표준 목록 버전 (BE가 준 version, 저장소 파일이면 "repo")
# 표준 목록에서 만든 캐시가 있는 모듈 (이름으로 찾아 불러온 것만 비운다)
CACHED = (
    "src.preprocess.preprocess", "src.normalize.candidates", "src.normalize.judge",
    "src.normalize.alias", "src.normalize.decide", "src.normalize.model_settings",
    "src.chatbot.query", "src.chatbot.score", "src.chatbot.catalog", "src.chatbot.agent",
)


class StandardsError(RuntimeError):
    """표준 목록 모양이 틀림(code=INVALID). 지금 쓰는 목록은 그대로"""
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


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


def _year(v) -> bool:
    return v is None or (isinstance(v, int) and not isinstance(v, bool))


def validate(std: dict) -> dict:
    """파일을 바꾸기 전에 표 구조와 실제 읽기 변환을 검사한다."""
    try:
        if any(not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows)
               for rows in std.values()):
            raise ValueError("표는 객체의 목록이어야 함")
        std = from_erd(copy.deepcopy(std))
        for table, rows in std.items():
            fields = {"project_domain": ("project_id", "domain_id"),
                      "project_client": ("project_id", "client_id")}.get(table, ("id",))
            if table == "entity_alias":
                continue
            if any(not isinstance(r.get(k), str) or not r[k] for r in rows for k in fields):
                raise ValueError(f"{table}: 필수 ID 없음")
            if table == "team" and any(not _year(r.get(k)) for r in rows for k in ("from_year", "to_year")):
                raise ValueError("team: from_year·to_year는 연도 정수 또는 빈 값")
        return preprocess.prepare_standard(std)
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        raise StandardsError("INVALID", f"표준 목록 형식 오류: {e}") from e


@preprocess.standard_update()
def apply(data: dict) -> dict:
    """{"version", "standard"} → 새 목록으로 바꾸고 {version, counts}. 지금 목록의 표가 하나라도 빠졌거나 비면 바꾸지 않는다.
    standard.entity_alias(ERD 별칭 표)가 있으면 BE 별칭으로 AI 별칭을 맞춘다 (BE가 원본, alias.py)."""
    global VERSION
    std = data.get("standard") if isinstance(data, dict) else None
    if not isinstance(std, dict):
        raise StandardsError("INVALID", "standard 없음")
    std = validate(std)
    aliases = std.pop("entity_alias", None)
    if aliases is not None and not isinstance(aliases, list):
        raise StandardsError("INVALID", "entity_alias는 목록이어야 함")
    need = [k for k, v in preprocess._standard().items() if isinstance(v, list) and v]
    missing = [k for k in need if not isinstance(std.get(k), list) or not std[k]]
    if missing:
        raise StandardsError("INVALID", f"빠졌거나 빈 표: {', '.join(missing)}")
    files = {RUNTIME_PATH: std}
    if isinstance(aliases, list):
        files[alias.BE_ALIAS_PATH] = [row for row in aliases if isinstance(row, dict)]
    try:
        # 단일 복원 파일에 표준·별칭·버전을 함께 보관한다. 재시작 때 같은 세대를 복원한다.
        saved_aliases = aliases
        if saved_aliases is None:
            saved_aliases = []
            if os.path.exists(alias.BE_ALIAS_PATH):
                with open(alias.BE_ALIAS_PATH, encoding="utf-8") as stream:
                    saved_aliases = json.load(stream)
        files[RUNTIME_PATH + ".snapshot.json"] = {
            "version": str(data.get("version") or "unknown"),
            "standard": {**std, "entity_alias": saved_aliases}}
        write_json_files(files)
    except (OSError, TypeError, ValueError) as e:
        raise StandardsError("STORE_FAILED", "표준·별칭 저장 실패. 이전 목록을 유지합니다") from e
    preprocess.STANDARD_PATH = RUNTIME_PATH
    clear_caches()
    VERSION = str(data.get("version") or "unknown")
    counts = {k: len(v) for k, v in std.items() if isinstance(v, list)}
    if isinstance(aliases, list):
        counts["entity_alias"] = len(aliases)
    return {"version": VERSION, "counts": counts}


def restore() -> bool:
    """마지막 갱신의 표준·BE 별칭·버전을 복원한다. 저장본이 없으면 저장소 목록 유지."""
    path = RUNTIME_PATH + ".snapshot.json"
    if not os.path.exists(path):
        # 이전 서버 버전이 저장한 표준도 재사용한다.
        if not os.path.exists(RUNTIME_PATH):
            return False
        path = RUNTIME_PATH
    try:
        with open(path, encoding="utf-8") as stream:
            data = json.load(stream)
    except (OSError, ValueError) as e:
        raise StandardsError("INVALID", "저장된 표준 목록을 읽을 수 없음") from e
    if path == RUNTIME_PATH:
        data = {"version": "unknown", "standard": data}
    apply(data)
    return True


def clear_caches() -> None:
    """갱신 잠금 안에서 표준 파생 캐시를 비운다 (후보·별칭·평가 관계·재사용 답)."""
    for name in CACHED:
        mod = sys.modules.get(name)
        for v in vars(mod).values() if mod else ():
            if isinstance(v, functools._lru_cache_wrapper):
                v.cache_clear()
    judge = sys.modules.get("src.normalize.judge")
    if judge:
        judge._reused.clear()
