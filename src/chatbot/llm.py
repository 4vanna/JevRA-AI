"""챗봇 LLM 호출 (OpenAI 호환 chat/completions → JSON 객체)

키·모델·주소: CHATBOT_LLM_API_KEY / CHATBOT_LLM_MODEL / CHATBOT_LLM_URL (환경 변수 → 저장소 루트 .env)
              CHATBOT 키가 없으면 GENERATOR_LLM_* 세 값을 묶음으로 쓴다 (키와 주소가 섞이지 않게)
같은 요청은 out/cache/chatbot에 저장해 다시 부르지 않는다 (평가 재현·비용).
평가용: USE_CACHE = False 면 캐시를 읽지 않고 새로 부른다 (재현성·비용 측정). TRACE 에 목록을 넣으면 호출마다 모델·토큰·시간을 쌓는다.
"""
from __future__ import annotations

import contextvars
import functools
import hashlib
import http.client
import json
import logging
import os
import re
import time
import urllib.error
import urllib.request

from src.preprocess.json_store import write_json_files

log = logging.getLogger("jevra.llm")         # main.py 의 jevra 로거 아래

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
CACHE = os.path.join(ROOT, "out", "cache", "chatbot")
DEFAULT_URL = "https://api.openai.com/v1/chat/completions"
USE_CACHE = True        # 재현성·비용 실험(eval/chat_stages.py --no-cache)에서만 끈다. judge.USE_CACHE 와 같은 뜻
TRACE: contextvars.ContextVar[list | None] = contextvars.ContextVar("llm_trace", default=None)   # 평가만 넣음. 기본은 기록 안 함


class LLMError(RuntimeError):
    """키 없음, 재시도 후에도 실패, 답이 JSON이 아님"""


@functools.lru_cache(maxsize=None)
def _dotenv() -> dict[str, str]:
    """저장소 루트 .env (프로세스에서 한 번만 읽는다). 값이 빈 줄은 뺀다."""
    path = os.path.join(ROOT, ".env")
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:
        pairs = (line.split("=", 1) for line in f if "=" in line)
        return {k: v.strip() for k, v in pairs if v.strip()}


def env(name: str) -> str | None:
    """환경 변수 → .env 순서. 환경 변수는 매번 읽는다."""
    return os.environ.get(name) or _dotenv().get(name)


def config() -> tuple[str | None, str, str]:
    """(키, 모델, 주소). CHATBOT_LLM_* 키가 있으면 그 묶음, 없으면 GENERATOR_LLM_* 묶음."""
    p = "CHATBOT_LLM_" if env("CHATBOT_LLM_API_KEY") else "GENERATOR_LLM_"
    return env(p + "API_KEY"), env(p + "MODEL") or "gpt-4o-mini", env(p + "URL") or DEFAULT_URL


def llm_json(system: str, user: str, retries: int = 4, model: str | None = None, timeout: float = 60) -> dict:
    """system + user → 답 속 JSON 객체. temperature 0, 캐시 사용. model: 이 호출만 다른 모델로 (없으면 설정 모델).
    timeout: 호출 한 번의 시간 초과(초). 대신할 방법이 있는 호출은 짧게 (조건 표기: 5초 뒤 Jev로)."""
    key, default, url = config()
    model = model or default
    if not key:
        raise LLMError("CHATBOT_LLM_API_KEY(또는 GENERATOR_LLM_API_KEY)가 없음")
    path = os.path.join(CACHE, hashlib.sha256(f"{model}\n{system}\n{user}".encode()).hexdigest()[:32] + ".json")
    trace = TRACE.get()
    if USE_CACHE:
        try:
            with open(path, encoding="utf-8") as f:
                cached = json.load(f)
            if isinstance(cached, dict):
                if trace is not None:
                    trace.append({"model": model, "cached": True, "in": 0, "out": 0, "sec": 0.0})
                return cached
        except (FileNotFoundError, json.JSONDecodeError, UnicodeDecodeError):
            pass  # 손상된 캐시는 재호출 후 원자적으로 교체한다.
    body = json.dumps({"model": model, "temperature": 0, "response_format": {"type": "json_object"},
                       "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}).encode()
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    err, start = None, time.perf_counter()
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                resp = json.loads(r.read())
            content = resp["choices"][0]["message"]["content"]
            data = json.loads(re.search(r"\{.*\}", content, re.S).group(0))
            break
        except urllib.error.HTTPError as e:
            err = e
            if e.code not in (429, 500, 502, 503, 504):
                raise LLMError(f"LLM HTTP {e.code}") from e
        except (OSError, http.client.HTTPException, KeyError, IndexError, TypeError, AttributeError,
                UnicodeDecodeError, json.JSONDecodeError) as e:   # 연결 끊김(RemoteDisconnected·IncompleteRead)도 재시도
            err = e
        if attempt < retries:
            time.sleep(2 ** attempt)
    else:
        raise LLMError(f"LLM 실패: {err}")
    if trace is not None:
        u = resp.get("usage") or {}
        trace.append({"model": model, "cached": False, "in": u.get("prompt_tokens", 0), "out": u.get("completion_tokens", 0),
                      "sec": round(time.perf_counter() - start, 3)})
    try:
        write_json_files({path: data})
    except OSError as e:                              # 캐시는 재사용용: 못 써도 받은 답은 쓴다
        log.warning("LLM 캐시 저장 실패: %s", e)
    return data
