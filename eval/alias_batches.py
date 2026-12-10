"""별칭 누적 효과: 빈 별칭 저장소에서 프로필을 배치로 나눠 별칭을 켠 채 차례로 정규화 → 배치별 Jev 호출 수·HR 비율·정밀도

사용법 (저장소 루트에서):
    python eval/alias_batches.py --name model        # 모델 별칭만 (자동 확정 답이 쌓임)
    python eval/alias_batches.py --hr --name hr      # + 배치가 끝나면 HR이 HR 검토 건을 정답으로 확정했다고 보고 HR 별칭 저장
    python eval/alias_batches.py --plot model hr experiments/alias_batches.png   # 저장된 결과 → 그래프 (호출 없음)

    별칭 저장소는 out/eval/alias_<name>/ 에 새로 만든다 (out/alias/ 운영 별칭은 건드리지 않음)
    요청마다 새 재사용 범위(memo)로 돌린다: 서버에서 프로필 하나 = 요청 하나와 같게
    Jev 응답은 캐시를 쓴다 → 시간은 캐시 적중에 따라 달라서 호출 수(캐시 포함)를 비용·시간의 기준으로 본다

출력: 배치별 표, out/eval/alias_<name>.json
"""
import argparse
import collections
import concurrent.futures
import glob
import json
import os
import shutil
import sys
import time

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "src"))
import pipeline  # noqa: E402
import alias  # noqa: E402  (pipeline이 경로를 넣은 뒤)
import decide  # noqa: E402
import judge  # noqa: E402


SERIES = {"model": ("모델 별칭만", "#257de0", "o"), "hr": ("+ HR 확정 별칭", "#f47230", "s")}   # dataviz 기본 팔레트 1·2번 (검증 통과)


def plot(names: list[str], dst: str):
    """배치별 Jev 호출(1천 건당)과 HR 비율을 나란히 (단위가 달라 축을 나눔)"""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib import font_manager
    have = {f.name for f in font_manager.fontManager.ttflist}
    plt.rcParams["font.family"] = next((f for f in ("AppleGothic", "NanumGothic", "Malgun Gothic") if f in have), "sans-serif")
    fig, axes = plt.subplots(1, 2, figsize=(11, 4), dpi=150)
    panels = [("Jev 호출 (표기 1천 건당)", lambda r: r["jev_calls"] / r["mentions"] * 1000, "{:.0f}"),
              ("HR 검토 비율 (%)", lambda r: r["hr_rate"] * 100, "{:.1f}%")]
    for ax, (title, f, fmt) in zip(axes, panels):
        for n in names:
            with open(os.path.join(ROOT, "out", "eval", f"alias_{n}.json"), encoding="utf-8") as fh:
                rows = json.load(fh)["batches"]
            label, color, marker = SERIES.get(n, (n, "#666666", "o"))
            x, y = [r["batch"] for r in rows], [f(r) for r in rows]
            ax.plot(x, y, color=color, linewidth=2, marker=marker, markersize=6, label=label)
            ax.annotate(fmt.format(y[-1]), (x[-1], y[-1]), xytext=(6, 0), textcoords="offset points",
                        va="center", fontsize=9, color="#191919")
            if n == names[0]:                                  # 첫 배치는 두 선이 거의 같아 한 번만, 점 위에
                ax.annotate(fmt.format(y[0]), (x[0], y[0]), xytext=(8, 6), textcoords="offset points",
                            va="bottom", ha="left", fontsize=9, color="#666666")
        ax.set_title(title, loc="left", fontsize=11, color="#191919")
        ax.set_xlabel("배치 (50명씩, 빈 별칭 저장소에서 시작)", fontsize=9, color="#666666")
        ax.set_xticks(range(1, len(x) + 1))
        ax.set_xlim(0.3, len(x) + 0.9)
        ax.set_ylim(0, ax.get_ylim()[1] * 1.08)
        ax.grid(axis="y", color="#e6e6e6", linewidth=0.8)
        ax.tick_params(colors="#666666", labelsize=9)
        for side in ("top", "right"):
            ax.spines[side].set_visible(False)
        for side in ("left", "bottom"):
            ax.spines[side].set_color("#cccccc")
    axes[0].legend(frameon=False, fontsize=9, loc="lower left")
    fig.tight_layout()
    fig.savefig(dst)
    print("그래프:", dst)


def main():
    if "--plot" in sys.argv:                                   # --plot <이름…> <저장 경로>
        args = sys.argv[sys.argv.index("--plot") + 1:]
        return plot(args[:-1], args[-1])
    ap = argparse.ArgumentParser()
    ap.add_argument("--profiles", default=os.path.join(ROOT, "data", "template", "profiles", "*.md"))
    ap.add_argument("--gold", default=os.path.join(ROOT, "data", "template", "gold_normalize.jsonl"))
    ap.add_argument("--batch", type=int, default=50, help="배치 크기 (프로필 수)")
    ap.add_argument("--workers", type=int, default=4, help="배치 안 동시 프로필 수")
    ap.add_argument("--hr", action="store_true", help="배치 뒤 HR 검토 건을 정답으로 확정해 HR 별칭 저장")
    ap.add_argument("--name", default="model")
    args = ap.parse_args()

    store = os.path.join(ROOT, "out", "eval", f"alias_{args.name}")
    shutil.rmtree(store, ignore_errors=True)                       # 빈 별칭 저장소에서 시작
    alias.ALIAS_PATH = os.path.join(store, "aliases.jsonl")
    alias.BE_ALIAS_PATH = os.path.join(store, "be_aliases.json")  # 없는 파일 → BE 별칭 없음
    alias._table.cache_clear()

    with open(args.gold, encoding="utf-8") as f:
        gold = {g["mention_id"]: g["gold"] for g in map(json.loads, f) if g["mention_id"]}
    paths = sorted(glob.glob(args.profiles))
    batches = [paths[i:i + args.batch] for i in range(0, len(paths), args.batch)]

    rows = []
    print(f"{'배치':>4}{'건수':>8}{'Jev 호출':>9}{'별칭 적중':>9}{'자동':>8}{'HR':>7}{'정밀도':>9}{'위험':>5}{'HR 별칭':>8}{'시간(초)':>9}")
    for b, part in enumerate(batches, 1):
        calls0, t0 = sum(judge.CALLS.values()), time.perf_counter()
        with concurrent.futures.ThreadPoolExecutor(args.workers) as pool:
            states = list(pool.map(lambda p: pipeline.run(p, use_alias=True), part))
        wall = time.perf_counter() - t0
        out = [o for s in states for o in s["output"]["mentions"] if o["mention_id"] in gold]
        ok = lambda o: (o["standard_id"] if o["status"] == "AUTO" else o["status"]) == gold[o["mention_id"]]
        auto = [o for o in out if o["status"] in ("AUTO", "EXCLUDED")]
        hr = [o for o in out if o["status"] == "HR"]
        saved = 0
        if args.hr:                                                # HR이 검토 건을 정답으로 확정 → 다음 배치부터 HR 별칭
            ms = {m["mention_id"]: m for s in states for m in s["pre"]["mentions"]}
            saved = sum(alias.save_hr(ms[o["mention_id"]], gold[o["mention_id"]]) for o in hr)
        r = {"batch": b, "profiles": len(part), "mentions": len(out), "jev_calls": sum(judge.CALLS.values()) - calls0,
             "alias_hits": sum(o["by"] == "alias" for o in out), "auto_rate": len(auto) / len(out), "hr_rate": len(hr) / len(out),
             "precision": sum(map(ok, auto)) / max(1, len(auto)), "bad": sum(not ok(o) for o in auto),
             "hr_saved": saved, "wall_s": round(wall, 1)}
        rows.append(r)
        print(f"{b:>4}{r['mentions']:>8}{r['jev_calls']:>9}{r['alias_hits'] / r['mentions']:>9.1%}{r['auto_rate']:>8.1%}"
              f"{r['hr_rate']:>7.1%}{r['precision']:>9.2%}{r['bad']:>5}{saved:>8}{r['wall_s']:>9}", flush=True)

    path = os.path.join(ROOT, "out", "eval", f"alias_{args.name}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"options": vars(args), "batches": rows}, f, ensure_ascii=False, indent=1)
    print("저장:", path, "| 별칭 저장소:", store)


if __name__ == "__main__":
    main()
