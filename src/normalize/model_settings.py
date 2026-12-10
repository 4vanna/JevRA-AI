"""정규화 모델 설정. 판정 실행과 별칭 저장이 함께 쓰며 서로를 import하지 않는다."""
from __future__ import annotations

import functools
import os

import yaml

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")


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
