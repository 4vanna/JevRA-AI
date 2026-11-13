"""프로필 파일 → 1차 파싱 JSON → 2차 전처리 JSON + 요약

사용법 (저장소 루트에서):
    python src/preprocess/run.py data/generated/*.md --out out
    python src/preprocess/run.py 폼입력.json --out out      # 폼 입력: 파싱 후 JSON 모양 → 파싱 건너뜀

출력:
    out/parsed/<파일ID>.json        1차: 파싱 결과 (원문 그대로 표 행으로 나눈 것)
    out/preprocessed/<파일ID>.json  2차: 전처리 결과 (정리값·비교용 키·mention)
"""
import argparse
import collections
import dataclasses
import json
import os

from parser import load_parsed, parse_profile
from preprocess import preprocess_profile


def save_json(data, out_dir: str, file_id: str) -> str:
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, f"{file_id}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    return path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="+")
    ap.add_argument("--out", default="out")
    args = ap.parse_args()

    stats = collections.Counter()
    for path in sorted(args.files):
        if path.endswith(".json"):              # 폼 입력
            with open(path, encoding="utf-8") as f:
                parsed = load_parsed(json.load(f))
        else:
            parsed = parse_profile(path)
        parsed_path = save_json(dataclasses.asdict(parsed), os.path.join(args.out, "parsed"), parsed.file_id)
        result = preprocess_profile(parsed)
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


if __name__ == "__main__":
    main()
