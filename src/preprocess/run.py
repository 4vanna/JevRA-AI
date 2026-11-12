"""프로필 파일 → 파싱·전처리 JSON + 요약

사용법 (저장소 루트에서):
    python src/preprocess/run.py data/samples/*.md --out out
"""
import argparse
import collections
import json
import os

from parser import parse_profile
from preprocess import preprocess_profile


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="+")
    ap.add_argument("--out", default="out")
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)

    stats = collections.Counter()
    for path in sorted(args.files):
        result = preprocess_profile(parse_profile(path))
        out_path = os.path.join(args.out, f"{result['file_id']}.json")
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)

        rows = result["project"]
        stats["파일"] += 1
        for table in ("project", "assignment", "profile_job", "member_job", "member_skill",
                      "certification", "expert_activity", "award", "core_competency", "mentions"):
            stats[table] += len(result[table])
        stats["고객사 2개 이상 행"] += sum(r["flags"]["multi_client"] for r in rows)
        stats["역할 핵심어 없음 행"] += sum(r["flags"]["role_unresolved"] for r in rows)
        stats["역할 직책만 행"] += sum(r["flags"]["role_title_only"] for r in rows)
        stats["기간만 있는 행"] += sum(r["flags"]["duration_only"] for r in rows)
        stats["기간 오류 행"] += sum(bool(r["errors"]) for r in rows)
        stats["경고"] += len(result["warnings"])
        print(f"{result['file_id']}: 프로젝트 {len(rows)}행, 자격증 {len(result['certification'])}행 → {out_path}")
        for w in result["warnings"]:
            print("  경고:", w)

    print("\n[요약]")
    for k, v in stats.items():
        print(f"  {k}: {v}")


if __name__ == "__main__":
    main()
