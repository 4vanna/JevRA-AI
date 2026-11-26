"""별칭 테이블: 이미 판정한 표기는 Jev를 다시 부르지 않고 표준 ID로 바로 매핑한다.

키 = (유형, 비교용 키, 문맥). 문맥이 다르면 재사용하지 않는다
    프로젝트: 같은 행 고객사 · 연도 충돌 여부 (고객사가 달라지면 같은 이름도 다른 사업일 수 있다)
    고객사  : 프로젝트명 속 고객사 (계열사 충돌 규칙이 이 값에 따라 달라진다)
값 = 표준 ID(HR은 라벨도) · 출처("hr" | 모델 키) · 확신도 · 판정 시각
같은 키는 HR이 모델 판정보다 이기고, 출처가 같으면 나중 것이 이긴다.

저장소: out/alias/aliases.jsonl (한 줄에 판정 하나, 덧붙이기만). DB 적재는 BE와 합의 후.
"""
from __future__ import annotations

import datetime
import functools
import json
import os

import yaml

from candidates import ROOT, _standard, clients_in_name, entity_types, make_key, row_client_ids, year_conflict

ALIAS_PATH = os.path.join(ROOT, "out", "alias", "aliases.jsonl")
LABELS = ("EXCLUDED", "HR_REVIEW:UNDECIDABLE", "HR_REVIEW:NEW")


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
    return table


def lookup(m: dict) -> dict | None:
    return _table().get(_k(m))


def save(m: dict, decision: str, source: str, confidence: float = 1.0, decided_by: str | None = None) -> bool:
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
    os.makedirs(os.path.dirname(ALIAS_PATH), exist_ok=True)
    with open(ALIAS_PATH, "a", encoding="utf-8") as f:
        f.write(json.dumps(e, ensure_ascii=False) + "\n")
    _put(_table(), e)
    return True


def save_hr(m: dict, decision: str, decided_by: str | None = None) -> bool:
    """HR 확정 판정 (POST /api/v1/normalize/hr-decisions)."""
    return save(m, decision, "hr", decided_by=decided_by)
