"""표준 ID의 화면 이름. 도구와 에이전트가 같은 캐시를 사용한다."""
from __future__ import annotations

import functools

from src.preprocess.preprocess import _standard


@functools.lru_cache(maxsize=1)
def names() -> dict[str, str]:
    """표준 ID → 이름. ID 앞글자(S·MS·C·P·R·D…)가 섹션마다 달라 한 사전에 담는다."""
    out = {}
    for section, rows in _standard().items():
        for r in rows:
            if "id" in r and r.get("name"):
                out[r["id"]] = str(r["name"])
    return out
