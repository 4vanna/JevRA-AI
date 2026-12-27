"""프로필 파일 → 1차 파싱 JSON → 2차 전처리 JSON + 요약

사용법 (저장소 루트에서):
    python -m src.preprocess.run data/generated/*.md --out out
    python -m src.preprocess.run 폼입력.json --out out      # 폼 입력: 파싱 후 JSON 모양 → 파싱 건너뜀

출력:
    out/parsed/<파일ID>.json        1차: 파싱 결과 (원문 그대로 표 행으로 나눈 것)
    out/preprocessed/<파일ID>.json  2차: 전처리 결과 (정리값·비교용 키·mention) — 형식은 docs/preprocess_output.md
    out/errors.json                 실패한 파일 (파일, 단계, 오류). 실패해도 다음 파일을 계속 처리한다
"""
import argparse
import collections
import dataclasses
import json
import os

from src.preprocess.parser import load_parsed, parse_profile
from src.preprocess.preprocess import preprocess_profile


class StageError(RuntimeError):
    """단계 실패. stage = 단계 이름, __cause__ = 원래 오류 (정규화 파이프라인 src/pipeline.py도 같이 쓴다)"""
    def __init__(self, stage: str, cause: Exception):
        super().__init__(f"{stage}: {type(cause).__name__}: {cause}")
        self.stage = stage


def save_json(data, out_dir: str, file_id: str) -> str:
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, f"{file_id}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    return path


def save_failures(failures: list[dict], out_dir: str, ok: int) -> None:
    """실패 목록 저장 + 단계별 요약. 실패가 없으면 이전 errors.json을 지운다."""
    path = os.path.join(out_dir, "errors.json")
    if failures:
        os.makedirs(out_dir, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(failures, f, ensure_ascii=False, indent=2)
    elif os.path.exists(path):
        os.remove(path)
    by_stage = collections.Counter(x["stage"] for x in failures)
    print(f"\n파일 {ok + len(failures)}개: 성공 {ok}, 실패 {len(failures)}" + (f" {dict(by_stage)} → {path}" if failures else ""))


def process(path: str) -> tuple[object, dict]:
    """파일 하나 → (파싱 결과, 전처리 결과). 실패하면 StageError."""
    stage = "parse"
    try:
        if path.endswith(".json"):              # 폼 입력
            with open(path, encoding="utf-8") as f:
                parsed = load_parsed(json.load(f))
        else:
            parsed = parse_profile(path)
        stage = "preprocess"
        return parsed, preprocess_profile(parsed)
    except Exception as e:
        raise StageError(stage, e) from e


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="+")
    ap.add_argument("--out", default="out")
    args = ap.parse_args()

    stats = collections.Counter()
    failures = []
    for path in sorted(args.files):
        try:
            parsed, result = process(path)
        except StageError as e:
            cause = e.__cause__
            failures.append({"file": path, "stage": e.stage, "error": f"{type(cause).__name__}: {cause}"})
            print(f"{path}: 실패 ({failures[-1]['stage']}: {failures[-1]['error']})")
            continue
        parsed_path = save_json(dataclasses.asdict(parsed), os.path.join(args.out, "parsed"), parsed.file_id)
        out_path = save_json(result, os.path.join(args.out, "preprocessed"), result["file_id"])

        rows = result["project"]
        stats["파일"] += 1
        for table in ("project", "assignment", "profile_job", "member_job", "member_skill",
                      "certification", "expert_activity", "award", "core_competency", "mentions"):
            stats[table] += len(result[table])
        stats["고객사 2개 이상 행"] += sum(r["flags"]["multi_client"] for r in rows)
        stats["역할 핵심어 없음 행"] += sum(r["flags"]["role_unresolved"] for r in rows)
        stats["역할 직책만 행"] += sum(r["flags"]["role_title_only"] for r in rows)
        stats["기간만 있는 행"] += sum(r["flags"]["duration_only"] for r in rows)
        for r in rows:                           # 오류 종류별 행 수 (한 행에 여러 종류면 각각 센다)
            for e in set(r["errors"]):
                stats[f"오류 행: {e}"] += 1
        stats["경고"] += len(result["warnings"])
        print(f"{result['file_id']}: 프로젝트 {len(rows)}행, 자격증 {len(result['certification'])}행 → {parsed_path}, {out_path}")
        for w in result["warnings"]:
            print("  경고:", w)

    print("\n[요약]")
    for k, v in stats.items():
        print(f"  {k}: {v}")
    save_failures(failures, args.out, stats["파일"])


if __name__ == "__main__":
    main()
