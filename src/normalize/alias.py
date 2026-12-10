"""별칭 테이블: 이미 판정한 표기는 Jev를 다시 부르지 않고 표준 ID로 바로 매핑한다.

키 = (유형, 비교용 키, 문맥). 문맥이 다르면 재사용하지 않는다
    프로젝트: 같은 행 고객사 · 연도 충돌 여부 (고객사가 달라지면 같은 이름도 다른 사업일 수 있다)
    고객사  : 프로젝트명 속 고객사 (계열사 충돌 규칙이 이 값에 따라 달라진다)
값 = 표준 ID(HR은 라벨도) · 출처("hr" | 모델 키) · 확신도 · 판정 시각
같은 키는 HR이 모델 판정보다 이기고, 출처가 같으면 나중 것이 이긴다.

저장소: out/alias/aliases.jsonl (한 줄에 판정 하나, 이전 기록을 보존해 원자적으로 교체).
BE 별칭(ERD entity_alias)이 원본: 표준 목록 갱신 때 함께 받아 out/alias/be_aliases.json에 두고, AI 별칭보다 우선한다.
is_active가 false인 BE 별칭은 같은 키의 AI 별칭까지 지운다 (BE에서 비활성화한 별칭으로 자동 확정하지 않게).
문맥이 빈 BE 별칭은 모든 문맥에 쓴다: BE는 HR 묶음 확정 별칭을 묶음 키로 저장해 프로젝트·고객사·팀은 context_key가 빈 값이고,
수동 등록 별칭도 문맥이 없다. 문맥까지 같은 HR 별칭이 먼저, 없으면 문맥 없는 BE 별칭, 그다음 모델 별칭.
비활성화도 같다: 문맥이 빈 BE 별칭을 끄면 같은 유형·키의 AI 별칭을 문맥과 상관없이 지운다.
"""
from __future__ import annotations

import datetime
import functools
import json
import os
import threading

import yaml

from candidates import ROOT, _standard, clients_in_name, entity_types, key_of, make_key, row_client_ids, year_conflict
from json_store import write_bytes_files, write_json_files
from preprocess import standard_update

ALIAS_PATH = os.path.join(ROOT, "out", "alias", "aliases.jsonl")
BE_ALIAS_PATH = os.path.join(ROOT, "out", "alias", "be_aliases.json")
LABELS = ("EXCLUDED", "HR_REVIEW:UNDECIDABLE", "HR_REVIEW:NEW")
_save_lock = threading.RLock()


@functools.lru_cache(maxsize=None)
def _ids(kind: str) -> frozenset[str]:
    return frozenset(x["id"] for x in _standard()[entity_types()[kind]["candidates"]])


def context_key(m: dict) -> str:
    ctx = m["context"]
    if m["type"] == "PROJECT":
        return f"{','.join(sorted(row_client_ids(ctx.get('clients') or [])))}|{int(year_conflict(m))}"
    if m["type"] == "CLIENT":
        return ",".join(sorted(clients_in_name(ctx.get("project"))))
    if m["type"] == "TEAM":            # 키가 같은 다른 팀을 사용 연도로 고른다
        return (ctx.get("start") or "")[:4]
    if m["type"] == "MEMBER_SKILL":    # 같은 이름이 분류마다 다른 ID
        return make_key(ctx.get("category") or "")
    if m["type"] == "SKILLSET":        # 같은 행 직무와 어긋나면 다른 판정
        return make_key(ctx.get("job") or "")
    return ""


def _k(m: dict) -> tuple:
    return m["type"], m["key"], context_key(m)


def _put(table: dict, e: dict) -> None:
    if e["type"] not in entity_types():
        return                                        # entity_types.yml에서 사라진 유형 (옛 별칭 파일)
    if e["decision"] not in LABELS and e["decision"] not in _ids(e["type"]):
        return                                        # standard.yml에서 사라진 ID
    k = (e["type"], e["key"], e["context"])
    old = table.get(k)
    if old is None or e["source"] == "hr" or old["source"] != "hr":
        table[k] = e


@functools.lru_cache(maxsize=None)
def _table() -> dict:
    table = {}
    if os.path.exists(ALIAS_PATH):
        with open(ALIAS_PATH, encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    _put(table, json.loads(line))
    if os.path.exists(BE_ALIAS_PATH):
        with open(BE_ALIAS_PATH, encoding="utf-8") as f:
            for r in json.load(f):
                _put_be(table, r)
    return table


def _put_be(table: dict, r: dict) -> None:
    """BE 별칭 한 줄 (ERD entity_alias). lookup_key가 없으면(HR이 손으로 넣은 별칭) alias_text로 키를 만들고 문맥은 빈 값."""
    t = r.get("entity_type") if isinstance(r, dict) else None
    if t not in entity_types():
        return
    key = r.get("lookup_key") or key_of(t, r.get("alias_text") or "")
    if not key:
        return
    k = (t, key, r.get("context_key") or "")
    if r.get("is_active") is False:
        for old in [x for x in table if x == k or (not k[2] and x[:2] == k[:2])]:   # 문맥 없는 BE 별칭 끄기 → 모든 문맥
            table.pop(old)
        return
    if r.get("standard_id") not in LABELS and r.get("standard_id") not in _ids(t):
        return
    table[k] = {"type": t, "key": key, "context": k[2], "decision": r["standard_id"], "source": "hr",
                "confidence": 1.0, "decided_at": r.get("decided_at") or r.get("created_at") or "",   # 판정 근거 문구에 씀 (없으면 KeyError)
                "raw": r.get("alias_text"), "from_be": True}


@standard_update()
def set_be_aliases(rows: list) -> None:
    """표준 목록 갱신 때 받은 BE 별칭 전체로 바꾼다."""
    write_json_files({BE_ALIAS_PATH: [r for r in rows if isinstance(r, dict)]})
    _table.cache_clear()


def lookup(m: dict) -> dict | None:
    """문맥까지 같은 별칭 → (그게 HR 별칭이 아니면) 문맥이 빈 BE 별칭이 있으면 그것"""
    table, k = _table(), _k(m)
    e = table.get(k)
    if k[2] and (e is None or e["source"] != "hr"):
        be = table.get((k[0], k[1], ""))
        if be and be.get("from_be"):
            return be
    return e


def save(m: dict, decision: str, source: str, confidence: float = 1.0, decided_by: str | None = None) -> bool:
    """동시 저장을 직렬화한다. 같은 HR 결정의 재전송은 저장 성공으로 인정한다."""
    with _save_lock:
        return _save(m, decision, source, confidence, decided_by)


def _save(m: dict, decision: str, source: str, confidence: float, decided_by: str | None) -> bool:
    """모델 판정은 표준 ID이면서 확신도가 그 모델·유형의 자동 확정 기준값 이상만 저장 (출력의 AUTO와 같은 기준).
    HR 판정은 라벨도 저장. 저장했으면 True."""
    import judge                                     # judge가 alias를 불러서, 순환을 피해 여기서
    t = None if source == "hr" else judge.auto_threshold(source, m["type"])
    if source != "hr" and (decision in LABELS or t is None or confidence < t):
        return False
    e = {"type": m["type"], "key": m["key"], "context": context_key(m), "decision": decision, "source": source,
         "confidence": confidence, "decided_at": datetime.datetime.now().isoformat(timespec="seconds"),
         "raw": m["raw"], "mention_id": m["mention_id"]}
    if decided_by:
        e["decided_by"] = decided_by                     # HR 담당자 ID (감사 기록)
    content = ""
    if os.path.exists(ALIAS_PATH):
        with open(ALIAS_PATH, encoding="utf-8") as f:
            content = f.read()
    if source == "hr":
        previous = next((r for line in reversed(content.splitlines()) if line.strip()
                         and (r := json.loads(line)).get("source") == "hr"
                         and r.get("mention_id") == m["mention_id"]
                         and (r.get("type"), r.get("key"), r.get("context")) == _k(m)), None)
        if previous and all(previous.get(k) == e.get(k) for k in ("decision", "mention_id", "decided_by")):
            return True
    content = content.rstrip("\n") + ("\n" if content else "") + json.dumps(e, ensure_ascii=False) + "\n"
    write_bytes_files({ALIAS_PATH: content.encode("utf-8")})
    _table.cache_clear()
    return True


def save_hr(m: dict, decision: str, decided_by: str | None = None) -> bool:
    """HR 확정 판정 (POST /api/v1/normalize/hr-decisions)."""
    return save(m, decision, "hr", decided_by=decided_by)
