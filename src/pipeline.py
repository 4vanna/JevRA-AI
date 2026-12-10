"""프로필 하나 → 정규화 결과까지 한 번에 (LangGraph)

    parse → preprocess → judge ──(재질의 구간 있음)──→ retry → output
                                └─(없음)───────────────────────↗

    parse      1단계: MD 파싱 (폼 JSON이면 load_parsed)
    preprocess 2단계: 정리값·비교용 키·mention, 행별 인접 행 문맥
    judge      3단계: 별칭 → 호출 전 규칙 → 후보 → Jev 판정 (행 단위, judge_row)
    retry      4단계: 확신도 중간 구간을 상위 후보로 좁혀 재질의 (decide.retry)
    output     5단계: 자동 반영·EXCLUDED·HR 분기 + 표준 ID 매핑 (decide.output) — 형식은 docs/normalize_output.md

사용법 (저장소 루트에서):
    python src/pipeline.py data/generated/V072.md --out out    # → out/parsed, out/preprocessed, out/normalized
    python src/pipeline.py 폼입력.json --out out
    여러 파일을 넣으면 실패한 파일은 건너뛰고 out/errors.json에 (파일, 단계, 오류)를 남긴다.

오류: 어느 단계에서 났는지 StageError.stage로 알 수 있다 (parse / preprocess / judge / retry / output).
"""
from __future__ import annotations

import collections
import concurrent.futures
import os
import sys
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "preprocess"), os.path.join(HERE, "normalize")]
import decide  # noqa: E402
from judge import judge_row, neighbors  # noqa: E402
from parser import load_parsed, parse_profile  # noqa: E402
from preprocess import preprocess_profile, standard_snapshot  # noqa: E402

WORKERS = 8         # 행 단위 Jev 요청 동시 수


class State(TypedDict, total=False):
    path: str               # 입력: MD 경로
    form: dict              # 입력: 폼 JSON (파싱 후 모양) — path 대신
    file_id: str            # 입력: 파일 ID (없으면 MD 파일 이름 / 폼의 file_id)
    member_id: str          # 입력: 구성원 ID (있으면 MD 제목·폼보다 우선)
    use_alias: bool         # 평가에서는 False (외운 답 방지)
    memo: dict              # 같은 표기 Jev 답 재사용 범위 (judge.judge_row memo). 실행 한 번마다 새로
    parsed: object
    pre: dict
    rows: dict              # row_id → mentions
    near: dict              # row_id → 인접 행 프로젝트명
    results: dict           # row_id → 판정 결과
    again: dict             # mention_id → 재질의 답
    usage: dict
    output: dict


def _map(fn, items):
    with concurrent.futures.ThreadPoolExecutor(WORKERS) as pool:
        return list(pool.map(fn, items))


def parse(s: State) -> State:
    p = load_parsed(s["form"]) if s.get("form") else parse_profile(s["path"], s.get("file_id"))
    if s.get("member_id"):
        p.person_id = s["member_id"]
    return {"parsed": p}


def preprocess(s: State) -> State:
    pre = preprocess_profile(s["parsed"])
    rows = collections.defaultdict(list)
    for m in pre["mentions"]:
        rows[m["row_id"]].append(m)
    return {"pre": pre, "rows": dict(rows), "near": {r: neighbors(pre["mentions"], r) for r in rows}}


def judge(s: State) -> State:
    rids = list(s["rows"])
    done = _map(lambda r: judge_row(s["rows"][r], s["near"][r], s.get("use_alias", True), memo=s["memo"]), rids)
    usage = collections.Counter()
    for _, u in done:
        usage.update(u)
    return {"results": {r: res for r, (res, _) in zip(rids, done)}, "usage": dict(usage)}


def has_retry(s: State) -> str:
    if not decide.RETRY:                                    # 재질의 끔(기본) → 바로 출력
        return "output"
    return "retry" if any(decide.route(r) == "RETRY" for rs in s["results"].values() for r in rs) else "output"


def retry(s: State) -> State:
    rids = [r for r, rs in s["results"].items() if any(decide.route(x) == "RETRY" for x in rs)]
    again = {}
    for a in _map(lambda r: decide.retry(s["rows"][r], s["results"][r], s["near"][r]), rids):
        again.update(a)
    return {"again": again}


def output(s: State) -> State:
    again = s.get("again") or {}
    out = []
    for rid, ms in s["rows"].items():
        by_id = {m["mention_id"]: m for m in ms}
        out += [decide.output(by_id[r["mention_id"]], r, again.get(r["mention_id"])) for r in s["results"][rid]]
    pre = s["pre"]
    return {"output": {"file_id": pre["file_id"], "member_id": pre.get("member_id"),
                       "summary": dict(collections.Counter(o["status"] for o in out)), "mentions": out}}


class StageError(RuntimeError):
    """파이프라인 단계 실패. stage = 노드 이름, __cause__ = 원래 오류"""
    def __init__(self, stage: str, cause: Exception):
        super().__init__(f"{stage}: {type(cause).__name__}: {cause}")
        self.stage = stage


def _staged(stage: str, fn):
    def node(s: State) -> State:
        try:
            return fn(s)
        except Exception as e:
            raise StageError(stage, e) from e
    return node


def build():
    g = StateGraph(State)
    for name, fn in [("parse", parse), ("preprocess", preprocess), ("judge", judge), ("retry", retry), ("output", output)]:
        g.add_node(name, _staged(name, fn))
    g.add_edge(START, "parse")
    g.add_edge("parse", "preprocess")
    g.add_edge("preprocess", "judge")
    g.add_conditional_edges("judge", has_retry, {"retry": "retry", "output": "output"})
    g.add_edge("retry", "output")
    g.add_edge("output", END)
    return g.compile()


GRAPH = build()


@standard_snapshot()
def run(path: str | None = None, form: dict | None = None, use_alias: bool = True,
        file_id: str | None = None, member_id: str | None = None, memo: dict | None = None) -> State:
    """프로필 하나 → 최종 State (parsed·pre·output 포함). memo: 여러 프로필이 같은 표기 답을 나눌 때 같은 dict를 넘긴다"""
    return GRAPH.invoke({"path": path, "form": form, "use_alias": use_alias, "file_id": file_id, "member_id": member_id,
                         "memo": {} if memo is None else memo})


def run_files(files: list[str], out: str, use_alias: bool = True) -> list[dict]:
    """여러 파일을 차례로 처리. 실패한 파일은 건너뛰고 실패 목록을 돌려준다 (out/errors.json에도 저장)."""
    import dataclasses
    import json

    from run import save_failures, save_json

    failures, done, memo = [], collections.Counter(), {}      # 같은 실행의 파일끼리 같은 표기 답을 나눈다
    for path in files:
        try:
            if path.endswith(".json"):
                with open(path, encoding="utf-8") as f:
                    s = run(form=json.load(f), use_alias=use_alias, memo=memo)
            else:
                s = run(path, use_alias=use_alias, memo=memo)
        except StageError as e:
            failures.append({"file": path, "stage": e.stage, "error": str(e.__cause__)})
            print(f"{path}: 실패 ({e})")
            continue
        except (OSError, ValueError) as e:            # 폼 JSON 읽기 실패 (그래프 시작 전)
            failures.append({"file": path, "stage": "read", "error": str(e)})
            print(f"{path}: 실패 ({e})")
            continue
        fid = s["pre"]["file_id"]
        save_json(dataclasses.asdict(s["parsed"]), os.path.join(out, "parsed"), fid)
        save_json(s["pre"], os.path.join(out, "preprocessed"), fid)
        dst = save_json(s["output"], os.path.join(out, "normalized"), fid)
        done["성공"] += 1
        print(dst, s["output"]["summary"])
    save_failures(failures, out, done["성공"])
    return failures


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="+", help="프로필 MD 또는 폼 JSON")
    ap.add_argument("--out", default="out")
    args = ap.parse_args()
    run_files(args.files, args.out)
