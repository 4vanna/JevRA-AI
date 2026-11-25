"""실험: LLM 없이 질의 조건 뽑기 — 질문 조각을 선택지로 Jev가 고르고, 연결 Jev로 표준 ID
docs/chatbot_query.md "방식 비교"의 ③. 새 이슈(LLM 없는 질의 해석)의 시작점.

    1. 질문을 1~4단어 조각으로 자른다 (조사를 뗀 형태도 같이, 쉼표는 이름 안에도 있어 자르지 않음)
    2. Jev 1회: 종류(기술·고객사·도메인·직무·스킬셋·역할·사람 이름)마다 "이 질문에서 ○○에 해당하는 조각은?" (선택지 = 조각 + 없음)
       고른 게 있으면 그 조각(과 겹치는 조각)을 빼고 한 번 더 물어 두 번째도 찾는다
    3. 같은 조각을 여러 종류가 고르면 확신 높은 쪽, 조각 바로 뒤가 "스킬셋"·"직무"면 그 종류로
    4. 연결 Jev (src/chatbot/query._judge). 실패·대상 아님이면 헷갈리기 쉬운 종류로 다시 연결 (확신 0.9 이상만)

비교 대상은 지금 방식(LLM → 연결 Jev)의 채점 결과라 eval/questions.py를 먼저 돌려 둔다.
    python eval/questions.py && python eval/jev_only.py
개발용, 정답이 query인 질문, 칸 6개(기술·고객사·도메인·직무·스킬셋·역할)만. 프로젝트·intent·기간은 아직 없음.
2026-11-25 결과: 여섯 칸 모두 맞음 89/126 (지금 방식 112/126)
"""
import collections
import concurrent.futures
import json
import os
import re
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "src", "chatbot"))
import query as Q  # noqa: E402
from candidates import index, resolve  # noqa: E402
from judge import call  # noqa: E402
from preprocess import make_key  # noqa: E402

FIELDS = ["skillIds", "clientIds", "domainIds", "jobIds", "skillsetIds", "roleIds", "projectIds"]
SIX = FIELDS[:6]                    # 앞 실험과 비교하는 6칸
SCORED = FIELDS + ["similarToProjectId"]
GUIDE = {"skillIds": "기술·언어·프레임워크·도구·제품 이름",
         "clientIds": "고객사·회사·기관 이름 (프로젝트 이름 안에 들어 있는 회사 이름은 제외)",
         "domainIds": "산업·도메인 이름 (통신, 금융, 제조, 공공, 미디어 …)",
         "work": "사람이 맡는 일이나 전문 분야의 이름: 프로젝트 역할(PM, PL, DBA, 백엔드 개발자, ○○ 담당, ○○ 엔지니어, ○○ 아키텍트), "
                 "'○○ 직무'의 ○○, '○○ 스킬셋'의 ○○, 직군('개발자', '아키텍트')",
         "employeeName": "특정 사람(구성원)의 이름"}
WORK = ("roleIds", "jobIds", "skillsetIds")     # "work"로 고른 조각은 규칙으로 셋 중 하나 (직무·스킬셋 뒷말, 직군만 쓴 말)
BARE_JOB = ("개발자", "아키텍트")
# 연결 실패·대상 아님일 때 다시 시도할 종류 (헷갈리기 쉬운 순서, 최대 2개)
RETRY = {"jobIds": ["roleIds"], "roleIds": [], "skillsetIds": ["roleIds"],
         "skillIds": ["clientIds", "skillsetIds"], "clientIds": ["skillIds", "domainIds"], "domainIds": ["clientIds", "skillsetIds"],
         "projectIds": ["clientIds", "domainIds"]}
JOSA = ("으로는", "에서는", "에서", "으로", "이랑", "까지", "부터", "에게", "중에",
        "로", "을", "를", "은", "는", "이", "가", "의", "에", "와", "과", "랑", "도", "만", "쪽", "중")
PICK_MIN = 0.5          # 조각 선택 확신 기준


def strip_josa(s: str) -> str:
    for _ in range(2):
        for j in JOSA:
            if s.endswith(j) and len(s) > len(j) + 1:
                s = s[: -len(j)].rstrip()
                break
    return s


def spans(q: str, longest: int = 4) -> list[str]:
    toks = [t.strip(",.") for t in re.split(r"[\s?!]+", q) if t.strip(",.")]
    out = []
    for n in range(1, longest + 1):
        for i in range(len(toks) - n + 1):
            s = " ".join(toks[i:i + n])
            out += [s, strip_josa(s)]
    return list(dict.fromkeys(x for x in out if x))


LONG = 8                # 프로젝트 이름 구간은 8단어까지
PROJECT_MIN = 0.7       # 구간과 1순위 표준 프로젝트의 글자 유사도 (개발용: 정답 0.71~1.00, 프로젝트 없는 질문 최고 0.55)


def ask(state: str, sp: list[str], exclude: dict, intent: bool = False) -> dict:
    qs = {"intent": {"type": "choice", "criteria": Q.INTENTS, "instructions":
                     "검색 목적 하나를 고른다 (위에서부터 먼저 맞는 것). 이전 대화를 이어 가는 질문이면 이어지는 목적을 고른다."}} if intent else {}
    for f, guide in GUIDE.items():
        opts = {f"c{i}": s for i, s in enumerate(sp) if not any(s in e or e in s for e in exclude.get(f, []))}
        opts["NONE"] = "해당하는 조각이 없다"
        qs[f] = {"type": "choice", "criteria": opts, "instructions":
                 f"이번 질문에서 {guide}에 해당하는 조각을 고른다. 이름 전체가 들어 있으면서 조사·동사·다른 단어가 가장 적게 붙은 조각을 고른다. "
                 "줄임말·한글 표기·영문 표기·오타도 이름으로 본다. 없으면 NONE. 이전 대화에서 이미 말한 조건은 빼고 이번 질문에 새로 나온 것만."}
    return call(state, qs, kind="조각선택")["answers"]


STOP = {"가진", "있는", "있고", "있어", "할", "해본", "써본", "가능한", "가능하고", "가능", "쓸", "줄", "아는", "잘하는", "경험",
        "사람", "사람들", "팀원", "팀원들", "인력", "기준", "참여한", "중", "중에서", "그중", "그중에", "그중에서"}
INNER_JOSA = ("에서", "으로", "에", "로", "을", "를", "은", "는")


YEAR = re.compile(r"^\d{2,4}년$")


def clean(span: str) -> str | None:
    """Jev가 고른 조각 정리: 끝 조사와 끝에 붙은 일반어("경험", "중에서")를 떼고,
    이름 중간에 일반어·연도 낱말이 있거나 중간 단어에 조사가 붙었으면(구 경계를 넘음) 버린다."""
    toks = strip_josa(span).split()
    while toks and (toks[-1] in STOP or YEAR.match(toks[-1])):
        toks = strip_josa(" ".join(toks[:-1])).split()
    while toks and (toks[0] in STOP or YEAR.match(toks[0])):
        toks = toks[1:]
    if not toks or any(t in STOP or YEAR.match(t) for t in toks) or any(t.endswith(INNER_JOSA) and len(t) > 2 for t in toks[:-1]):
        return None
    return " ".join(toks)


def link(question: str, items: list[tuple[str, list[tuple[str, bool]]]]) -> list[dict]:
    """(조각, [(종류, Jev도 고름)]) → resolved. 차례로 연결해 처음 성공한 종류로.
    Jev가 고르지 않은 종류로 다시 연결할 때는 확신 0.9 이상만."""
    out = [None] * len(items)
    for k in range(4):
        todo = [i for i, (_, kinds) in enumerate(items)
                if len(kinds) > k and (out[i] is None or out[i]["status"] in ("unresolved", "excluded"))]
        if not todo:
            break
        for i, x in zip(todo, Q._judge(question, [(items[i][1][k][0], items[i][0]) for i in todo])):
            picked = items[i][1][k][1]
            if out[i] is None or (x["status"] == "linked" and (picked or x["confidence"] >= Q.FALLBACK_MIN)):
                out[i] = x
    return out


def kinds_for(span: str, picks: list[tuple[str, float]], question: str) -> list[tuple[str, bool]]:
    """조각의 후보 종류 순서 [(종류, Jev도 고름)]: Jev 확신 순, 그다음 헷갈리기 쉬운 종류.
    work(역할·직무·스킬셋)는 정답 기준과 같은 규칙: 뒤에 '직무'·직군만 쓴 말 → 직무, 뒤에 '스킬셋'·스킬셋 이름 그대로 → 스킬셋, 그 밖 → 역할만.
    사람 이름은 종류에 넣지 않는다 (연결이 안 되면 이름으로, extract에서)."""
    followed = lambda w: re.search(re.escape(span) + r"\s*" + w, question)
    skillset = followed("스킬셋") or make_key(span) in index("SKILLSET").exact
    kinds = []
    for f, _ in sorted(picks, key=lambda x: -x[1]):
        if f == "employeeName":
            continue
        if f == "work":
            f = "jobIds" if followed("직무") or span in BARE_JOB else "skillsetIds" if skillset else "roleIds"
        elif f == "skillsetIds" and not skillset:
            f = "skillIds"                                     # 스킬셋은 명시적일 때만
        if f not in [k for k, _ in kinds]:
            kinds.append((f, True))
    for f in RETRY.get(kinds[0][0], []) if kinds else []:
        if f not in [k for k, _ in kinds] and f not in WORK[1:]:   # 직무·스킬셋은 표시가 있을 때만
            kinds.append((f, False))
    return kinds[:4]


def project_span(question: str) -> str | None:
    """3~8단어 구간 중 1순위 표준 프로젝트와 글자 유사도가 가장 높은 구간 (PROJECT_MIN 이상). Jev 호출 없음."""
    best = (PROJECT_MIN, None)
    for s in spans(question, LONG):
        if len(s.split()) >= 3:
            c = resolve(Q._mention(0, "projectIds", s, question)).get("candidates") or []
            if c and c[0][1] >= best[0]:
                best = (c[0][1], s)
    return best[1]


MARKERS = {"스킬셋": "skillsetIds", "직무": "jobIds"}


def marker_links(question: str) -> list[dict]:
    """표시 단어 바로 앞 1~4단어를 그 종류로 연결해, 연결되는 것 중 가장 긴 조각 하나씩 (Jev가 놓친 '○○ 스킬셋·직무' 보완)."""
    out = []
    toks = [t.strip(",.") for t in re.split(r"[\s?!]+", question) if t.strip(",.")]
    for i, t in enumerate(toks):
        field = next((f for w, f in MARKERS.items() if t.startswith(w)), None)
        if not field:
            continue
        cands = [" ".join(toks[j:i]) for j in range(max(0, i - 4), i)]          # 긴 것부터
        cands = [strip_josa(c) if j == 0 else c for j, c in enumerate(cands)]
        for x in Q._judge(question, [(field, c) for c in cands]):
            if x["status"] == "linked":
                out.append(x)
                break
    return out


def extract(req: dict) -> tuple[dict, dict]:
    """요청 → (칸 → 표준 ID 집합, 고른 조각 {조각: [(종류, 확신)]}). 칸 "_intent"·"_name"·"_resolved"에 intent·사람 이름·연결 결과"""
    base = Q._base(req)
    state, sp = Q._user_message(req, base), spans(req["question"])
    picked = collections.defaultdict(list)
    first = ask(state, sp, {}, intent=True)
    intent = first.pop("intent")["choice"]
    for f, v in first.items():
        if v["choice"] != "NONE" and v["confidence"] >= PICK_MIN:
            picked[f].append((sp[int(v["choice"][1:])], v["confidence"]))
    for _ in range(2):                         # 고른 조각(과 겹치는 조각)을 빼고 다시: 두 번째, (work가 둘이면) 세 번째
        if not picked or (_ and len(picked.get("work", [])) < 2):
            break
        again = ask(state, sp, {f: [s for s, _ in v] for f, v in picked.items()})
        for f in [f for f in picked if not _ or f == "work"]:
            v = again[f]
            if v["choice"] != "NONE" and v["confidence"] >= PICK_MIN:
                picked[f].append((sp[int(v["choice"][1:])], v["confidence"]))
    best = collections.defaultdict(list)                       # 조각 → [(종류, 확신)]
    for f, v in picked.items():
        for s, c in v:
            best[s].append((f, c))
    cleaned = collections.defaultdict(list)                    # 정리한 조각 → [(종류, 확신)]
    for s, picks in best.items():
        c = clean(s)
        if c:
            cleaned[c] += picks
    best = cleaned
    top = lambda picks: max(picks, key=lambda x: x[1])[0]
    items = [(s, kinds_for(s, picks, req["question"])) for s, picks in best.items()]
    names = [s for s, picks in best.items() if top(picks) == "employeeName"]
    items = [(s, k) for s, k in items if k]
    for s in {clean(x) for x in spans(req["question"])} - {None} - {x for x, _ in items}:   # 표준 역할 이름 그대로 (Jev가 놓친 역할)
        if index("ROLE").exact.get(make_key(s)):
            items.append((s, [("roleIds", True)]))
    items = [(s, k) for s, k in items                          # 다른 조각 안에 든 짧은 조각은 뺀다 ("데이터 엔지니어" 안의 "엔지니어")
             if not any(s != t and re.search(r"(^|\s)" + re.escape(s) + r"($|\s)", t) for t, _ in items)]
    marked = marker_links(req["question"])                  # "○○ 스킬셋", "○○ 직무"
    items = [(s, k) for s, k in items if not any(s in m["text"] for m in marked)]
    proj = project_span(req["question"])
    if proj:
        start = req["question"].find(proj)
        overlaps = lambda x: (i := req["question"].find(x)) >= 0 and i < start + len(proj) and start < i + len(x)
        items = [(s, k) for s, k in items if not overlaps(s)] + [(proj, [("projectIds", True)])]
    q = req["question"]
    resolved = link(q, items) if items else []
    for i, (s, _) in enumerate(items):                         # 사람 이름이 가장 확신 높은 조각은 확실히 연결될 때만 연결 (규칙 일치·0.9 이상)
        x = resolved[i]
        if s in names and (x["status"] != "linked" or x["confidence"] < Q.FALLBACK_MIN):
            resolved[i] = None
        elif s in names:
            names.remove(s)
    resolved = [x for x in resolved if x] + marked
    projects = [t["text"] for t in resolved if t["field"] == "projectIds" and t["status"] == "linked"]
    filt = collections.defaultdict(set)
    for t in resolved:
        if t["status"] != "linked":
            continue
        if t["field"] == "clientIds" and any(Q._in_project(q, t["text"], p) for p in projects):
            t.update(status="excluded", standardIds=[], hrReason="IN_PROJECT_NAME")   # 프로젝트 이름 속 고객사
            continue
        if t["field"] == "projectIds" and "비슷" in q:
            filt["similarToProjectId"].update(t["standardIds"])   # 비슷한 경험의 기준 프로젝트
            continue
        filt[t["field"]].update(t["standardIds"])
    for f, v in base["filters"].items():
        if f in FIELDS:
            filt[f].update(v)
    if base["target"].get("similarToProjectId"):
        filt["similarToProjectId"].add(base["target"]["similarToProjectId"])
    filt["_intent"], filt["_name"], filt["_resolved"] = intent, names[0] if names else None, resolved
    return filt, best


MONTH = re.compile(r"다음\s*달|담달|이번\s*달|(?:\d{4}\s*년\s*|내년\s*)?\d{1,2}\s*월")
PERIOD = re.compile(r"작년|올해|최근\s*\d+\s*년")
ENDED = re.compile(r"끝난|끝나|끝났|종료|마친|완료된")


def build_query(req: dict) -> dict:
    """query.build_query와 같은 모양, LLM 없이. 기간·끝난 프로젝트·상위 N명·N년 차 이상은 규칙."""
    q, asked = req["question"], req.get("askedAt") or "2026-11-25"
    base = Q._base(req)
    filt, _ = extract(req)
    intent, name, resolved = filt.pop("_intent"), filt.pop("_name"), filt.pop("_resolved")
    filters = json.loads(json.dumps(base["filters"]))
    target = dict(base["target"])
    for f, ids in filt.items():
        if f == "similarToProjectId":
            target[f] = sorted(ids)[0]
        elif ids:
            filters[f] = sorted(set(filters.get(f, [])) | ids)
    if filters.get("skillIds"):
        ms = [m for x in filters["skillIds"] for m in Q.member_skill_ids().get(x, [])]
        if ms:
            filters["memberSkillIds"] = list(dict.fromkeys(ms))
    num = lambda pat: int(m[1]) if (m := re.search(pat, q)) else None
    month, period = MONTH.search(q), PERIOD.search(q)
    if month:
        filters["availability"] = Q.resolve_month(month[0], asked)
    if period:
        filters["period"] = Q.resolve_period(period[0], asked)
    if ENDED.search(q):
        filters["projectStatus"] = "ended"
    if (years := num(r"(\d+)\s*년\s*차?\s*이상")):
        filters["minCareerYears"], filters["careerScope"] = years, "total"
    if name:
        target["employeeName"] = name
    intent = intent if intent in Q.INTENTS else base["intent"] or "employee_search"
    if intent == "employee_search" and (filters.get("clientIds") or target.get("similarToProjectId")):
        intent = "similar_experience"
    elif intent == "employee_search" and month:
        intent = "available_staff"                               # 투입 가능 시점이 있으면 투입 가능 인력
    return {"type": "query", "intent": intent, "filters": filters, "target": target,
            "resolved": [x for x in resolved if x], "limit": num(r"(\d+)\s*명") or Q.DEFAULT_LIMIT}


def main():
    rows = [json.loads(line) for line in open(os.path.join(ROOT, "data", "questions", "dev.jsonl"), encoding="utf-8")]
    rows = {r["id"]: r for r in rows if r["gold"]["type"] == "query"}
    now = {}
    for line in open(os.path.join(ROOT, "out", "eval", "questions_dev.jsonl"), encoding="utf-8"):
        r = json.loads(line)
        if r["id"] in rows and "pred" in r:
            now[r["id"]] = {**r["pred"].get("filters", {}), **r["pred"].get("target", {})} if r["pred"]["type"] == "query" else {}

    def run(r):
        req = {"question": r["question"], "askedAt": r["asked_at"], "history": r.get("history") or [], "pending": r.get("pending")}
        return (r["id"], *extract(req))

    with concurrent.futures.ThreadPoolExecutor(6) as ex:
        res = list(ex.map(run, rows.values()))
    def as_set(d, f):
        v = d.get(f)
        return set(v) if isinstance(v, list) else ({v} if v else set())

    st = collections.defaultdict(lambda: [0] * 7)      # 맞음(실험), 맞음(지금), tp, 예측, tp, 예측, 정답
    ok = {"6": [0, 0], "8": [0, 0]}
    for rid, filt, _ in res:
        gq = rows[rid]["gold"]["query"]
        g, p = {**gq["filters"], **gq["target"]}, now.get(rid, {})
        good = {"6": [True, True], "8": [True, True]}
        for f in SCORED:
            gs, js, ls = as_set(g, f), set(filt.get(f, set())), as_set(p, f)
            if not (gs or js or ls):
                continue
            s = st[f]
            s[0] += js == gs; s[1] += ls == gs; s[2] += len(js & gs); s[3] += len(js); s[4] += len(ls & gs); s[5] += len(ls); s[6] += len(gs)
            for k in ("6", "8") if f in SIX else ("8",):
                good[k][0] &= js == gs; good[k][1] &= ls == gs
        for k in ok:
            ok[k][0] += good[k][0]; ok[k][1] += good[k][1]
    pc = lambda a, b: f"{a / b:.0%}" if b else "-"
    print(f"질문 {len(res)}개 · 6칸 모두 맞음: 실험 {ok['6'][0]} / 지금 방식 {ok['6'][1]} · 8칸(+프로젝트·기준 프로젝트): 실험 {ok['8'][0]} / 지금 방식 {ok['8'][1]}")
    print("칸                 실험 일치 지금 일치 | 실험 정밀·재현 | 지금 정밀·재현")
    for f in SCORED:
        s = st[f]
        print(f"{f:<18} {s[0]:>8} {s[1]:>9} | {pc(s[2], s[3]):>5} {pc(s[2], s[6]):>5} | {pc(s[4], s[5]):>5} {pc(s[4], s[6]):>5}")
    print("\n틀린 예")
    for rid, filt, best in res[:200]:
        gq = rows[rid]["gold"]["query"]
        g = {**gq["filters"], **gq["target"]}
        bad = [(f, sorted(filt.get(f, [])), g.get(f)) for f in SCORED if set(filt.get(f, set())) != as_set(g, f)]
        if bad:
            print(f"- {rid} {rows[rid]['question'][:60]}\n    조각 {dict(best)}\n    틀린 칸 {bad}")


if __name__ == "__main__":
    main()
