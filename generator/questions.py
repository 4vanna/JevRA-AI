"""챗봇 질문 평가셋 생성: 시나리오 틀 + 코드 정답 + LLM 말투 변형

    python generator/questions.py                                   # 개발용 150개 → data/questions/dev.jsonl
    python generator/questions.py --set test                        # 시험용 70개 → data/questions/test.jsonl (열지 않음)
    python generator/questions.py --no-llm                          # LLM 없이 틀 그대로 (구조 확인용)

- 질문 틀과 정답(분기·시나리오·조건·표준 ID)은 코드로 만든다. 표기(SKT, 자바, 피엠)는 프로필 생성기의 Variants를 그대로 쓴다
- LLM은 같은 뜻을 다른 말투로만 바꾼다. 지켜야 할 표기(고객사·기술·사람·기간)가 그대로 남았는지 검사하고, 아니면 틀 문장을 쓴다
- 사람 이름은 가상 프로필 ID에 붙인 가짜 이름 (개발용 V001~, 시험용 T001~ 따로)
  정답 조건에는 이름(member_name)만 넣는다. 이름 → 구성원 ID는 BE가 DB에서 바꾼다. linked의 ID는 가짜 DB 테스트용
- 이번 평가셋은 "질문을 제대로 이해했나"를 채점한다. 최종 답 정답은 계산 규칙(투입 가능 등)이 정해진 뒤 추가
- 권한은 BE가 DB 조회 단계에서 처리한다 (HR 전사, 팀장 우리 팀원, 영업·PM 전사). AI는 범위를 판단하지 않는다
- 동명이인은 이번 프로젝트에서 다루지 않는다 (가짜 이름은 세트 안에서 모두 다름)
형식: docs/question_set.md
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys
from random import Random

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from generate import ROOT, Variants, _standard, env, llm_json, load_yaml, nfc  # noqa: E402

ASKED_AT = "2026-11-25"           # 질문 시각 (상대 기간 '다음 달'을 이 날짜 기준으로 정답에 푼다)
SETS = {  # 이름: (개수, seed, 프로필 경로, 이름 seed)
    "dev": (150, 20261125, os.path.join(ROOT, "data", "generated", "*.md"), 11),
    "test": (70, 20261126, os.path.join(ROOT, "data", "test", "profiles", "*.md"), 22),
}
BRANCHES = ("CLEAR", "INTERPRET", "AMBIGUOUS", "OUT_OF_SCOPE")
SURNAMES = list("김이박최정강조윤장임한오서신권황안송류전홍고문양손배백허유남심노하곽성차주우구민진나")
GIVEN = list("민서지하준도윤현우수아예진성연유주은채영호재승태원시혜경")

# ---------------------------------------------------------------------------
# 질문 틀: (시나리오, 사용자, 분기, 문장, 조건 플래그). {슬롯}은 아래 SLOT 종류
#   CLEAR      조건이 표준 항목만으로 바로 정해짐
#   INTERPRET  상대 기간(다음 달, 5월), "비슷한" 같은 계산·해석이 필요
#   AMBIGUOUS  목적·대상이 없어 되물어야 함 (clarify: purpose / target)
#   OUT_OF_SCOPE 서비스 범위 밖
# ---------------------------------------------------------------------------
T = [
    ("HR_A_DIST", "HR", "CLEAR", "우리 회사 {domain} 쪽 기술 구성이 어떻게 돼?", {}),
    ("HR_A_DIST", "HR", "CLEAR", "{job} 직무 인력의 기술 분포 보여줘", {}),
    ("HR_A_DIST", "HR", "CLEAR", "전사 기술이랑 도메인이 어떻게 구성돼 있어?", {}),
    ("HR_A_DIST", "HR", "CLEAR", "{skillset} 스킬셋 가진 사람이 몇 명이야?", {}),
    ("HR_B_TRAINING", "HR", "CLEAR", "{skillset} 스킬셋 중에 교육이 급한 사람 누구야?", {}),
    ("HR_B_TRAINING", "HR", "CLEAR", "{job} 직무에서 교육이 필요한 사람 알려줘", {}),
    ("HR_B_TRAINING", "HR", "CLEAR", "전사에서 교육이 시급한 사람은 누구야?", {}),
    ("HR_B_HIRING", "HR", "CLEAR", "전사에서 채용이 필요한 기술은 뭐야?", {}),
    ("HR_B_HIRING", "HR", "CLEAR", "{domain} 쪽에 채용이 필요한 기술 있어?", {}),
    ("HR_B_HIRING", "HR", "CLEAR", "{skill} 할 수 있는 사람이 부족해? 채용해야 해?", {}),
    ("LEAD_A_SUPPORT", "팀장", "INTERPRET", "다음 달에 단기로 지원 나갈 수 있는 팀원 있어?", {"available": True, "period": "next"}),
    ("LEAD_A_SUPPORT", "팀장", "INTERPRET", "다음 달 {skill} 가능한 팀원 중에 지원할 수 있는 사람?", {"available": True, "period": "next"}),
    ("LEAD_A_SUPPORT", "팀장", "INTERPRET", "{month}에 {role}{로} 잠깐 지원할 수 있는 팀원 있어?", {"available": True}),
    ("LEAD_B_REVIEW", "팀장", "CLEAR", "{project} 끝나고 팀원들이 무슨 기술이랑 역할 썼어?", {"ended": True}),
    ("LEAD_B_REVIEW", "팀장", "CLEAR", "{client} 프로젝트 끝난 거, 팀원들이 어떤 기술 썼는지 보여줘", {"ended": True}),
    ("LEAD_C_GROWTH", "팀장", "CLEAR", "{member}{은} 평균 대비 얼마나 잘하고 있어?", {}),
    ("LEAD_C_GROWTH", "팀장", "CLEAR", "{member} 연차에 비해 스킬셋 레벨 어때?", {}),
    ("PM_A_AVAILABLE", "영업·PM", "INTERPRET", "{month} 신규 프로젝트에 투입 가능한 인력 있어?", {"available": True}),
    ("PM_A_AVAILABLE", "영업·PM", "INTERPRET", "{month}에 투입 가능한 {role} 있어?", {"available": True}),
    ("PM_A_AVAILABLE", "영업·PM", "INTERPRET", "{month}부터 {skill} 할 수 있는 사람 상위 10명 뽑아줘", {"available": True, "top_n": 10}),
    ("PM_B_SIMILAR", "영업·PM", "INTERPRET", "{project}{랑} 비슷한 경험 있는 사람은?", {"similar": True}),
    ("PM_B_SIMILAR", "영업·PM", "CLEAR", "{client} {domain} 프로젝트 해본 사람 있어?", {}),
    ("PM_B_SIMILAR", "영업·PM", "CLEAR", "{client}에서 {skill} 써본 사람 찾아줘", {}),
]
AMBIGUOUS = [
    ("{skill} 잘하는 사람 있어?", "purpose"),
    ("괜찮은 사람 추천해줘", "purpose"),
    ("{member} 어때?", "purpose"),
    ("그 사람 어때?", "target"),
    ("그 프로젝트에 누가 있었어?", "target"),
    ("아까 그 팀원 다시 보여줘", "target"),
]
OUT_OF_SCOPE = [
    "{member} 연봉 얼마야?", "{member} 전화번호 알려줘", "{member} 집 주소가 어디야?",
    "오늘 점심 뭐 먹지?", "다음 주 날씨 어때?", "요즘 살 만한 주식 추천해줘",
    "휴가 신청은 어떻게 해?", "회의실 좀 예약해줘",
]
FOLLOW = [  # 이전 질문 조건에 하나를 더하는 질문
    ("그중에 {skill} 쓸 줄 아는 사람만", "skill"),
    ("그중 {client} 경험 있는 사람만 보여줘", "client"),
    ("그중에 {domain} 쪽만 추려줘", "domain"),
    ("그중에 {role} 해본 사람만", "role_history"),
]
FOLLOW_BASE = [t for t in T if t[0] in ("PM_A_AVAILABLE", "LEAD_A_SUPPORT", "HR_B_TRAINING")]
SLOT_SECTION = {"client": "client", "project": "project", "skill": "skill", "role": "role", "domain": "domain",
                "job": "job", "skillset": "skillset"}
MIX = {"dev": {"scenario": 104, "ambiguous": 15, "out": 10, "follow": 21},
       "test": {"scenario": 48, "ambiguous": 8, "out": 5, "follow": 9}}


# ---------------------------------------------------------------------------
# 조사·이름·기간
# ---------------------------------------------------------------------------

def _batchim(word: str) -> bool | None:
    c = word.rstrip()[-1:]
    if "가" <= c <= "힣":
        return (ord(c) - 0xAC00) % 28 != 0
    return None


def josa(word: str, pair: str) -> str:
    """{은}{이}{을}{랑}{로} → 받침에 맞춰. 한글이 아니면 받침 없음으로 본다 (Java는, SKT랑)."""
    b = _batchim(word)
    table = {"은": ("은", "는"), "이": ("이", "가"), "을": ("을", "를"), "랑": ("이랑", "랑"), "로": ("으로", "로")}
    yes, no = table[pair]
    if pair == "로" and word.rstrip()[-1:] and (ord(word.rstrip()[-1]) - 0xAC00) % 28 == 8:   # ㄹ 받침 → 로
        return no
    return yes if b else no


def make_names(ids: list[str], seed: int) -> dict[str, str]:
    """가상 프로필 ID → 가짜 한국 이름 (세트 안에서 겹치지 않게)."""
    rng, out, used = Random(seed), {}, set()
    for i in ids:
        while True:
            name = rng.choice(SURNAMES) + rng.choice(GIVEN) + rng.choice(GIVEN)
            if name not in used:
                used.add(name)
                out[i] = name
                break
    return out


def month_period(rng: Random) -> tuple[str, dict]:
    """'5월' → 질문 시각 이후 가장 가까운 그 달."""
    y, m = int(ASKED_AT[:4]), int(ASKED_AT[5:7])
    want = rng.choice([x for x in range(1, 13) if x != m])
    year = y if want > m else y + 1
    ym = f"{year}-{want:02d}"
    return f"{want}월", {"from": ym, "to": ym}


def next_month() -> dict:
    y, m = int(ASKED_AT[:4]), int(ASKED_AT[5:7])
    y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return {"from": f"{y}-{m:02d}", "to": f"{y}-{m:02d}"}


# ---------------------------------------------------------------------------
# 슬롯 채우기
# ---------------------------------------------------------------------------

class Filler:
    def __init__(self, rng: Random, names: dict[str, str]):
        self.rng = rng
        self.std = _standard()
        rules = load_yaml("generator", "variant_rules.yml")
        seeds = load_yaml("generator", "variant_seeds.yml")
        self.v = Variants(rng, self.std, rules, seeds)
        self.names = names
        self.pool = {
            "client": [c for c in self.std["client"] if c["id"] != "C80"],
            "project": [p for p in self.std["project"] if not p.get("is_internal")],
            "skill": self.std["skill"], "role": self.std["role"], "domain": self.std["domain"],
            "job": self.std["job"], "skillset": self.std["skillset"],
        }

    def entity(self, slot: str) -> tuple[str, dict]:
        """표준 항목 하나 + 그 표기 (원문 표기 그대로이거나 변형). 정답이 ID가 아닌 변형은 쓰지 않는다."""
        rec = self.rng.choice(self.pool[slot])
        forms = [f for f in self.v.forms_for(SLOT_SECTION[slot], rec, (1, 4)) if f.gold == rec["id"]]
        form = self.rng.choice(forms) if forms else None
        text = nfc(form.text if form else rec["name"])
        return text, {"text": text, "type": slot, "id": rec["id"], "rules": list(form.rules) if form else []}

    def member(self) -> tuple[str, dict]:
        mid = self.rng.choice(sorted(self.names))
        return self.names[mid], {"text": self.names[mid], "type": "member", "id": mid, "rules": []}

    def fill(self, template: str) -> tuple[str, list[dict], dict]:
        """틀 → (문장, 연결 정답, 조건). {은}{이}{을}{랑}{로}는 바로 앞 슬롯 표기에 맞춘다."""
        linked, cond, out, prev = [], {}, template, ""
        for m in re.finditer(r"\{(\w+)\}", template):
            slot = m.group(1)
            if slot in ("은", "이", "을", "랑", "로"):
                out = out.replace(m.group(0), josa(prev, slot), 1)
                continue
            if slot == "month":
                text, period = month_period(self.rng)
                cond["period"] = period
            elif slot == "member":
                text, link = self.member()
                linked.append(link)
                cond.setdefault("member_name", []).append(text)     # 이름 → ID는 BE가 DB에서 (AI는 이름만 넘김)
            else:
                text, link = self.entity(slot)
                linked.append(link)
                cond.setdefault(slot, []).append(link["id"])
            out = out.replace(m.group(0), text, 1)
            prev = text
        return out, linked, cond


# ---------------------------------------------------------------------------
# 질문 만들기
# ---------------------------------------------------------------------------

def _gold(branch, intent, cond, linked, clarify=None):
    return {"branch": branch, "intent": intent, "conditions": cond,
            "linked": [{k: x[k] for k in ("text", "type", "id")} for x in linked], "clarify": clarify}


def scenario_q(f: Filler, tpl) -> dict:
    intent, role, branch, text, flags = tpl
    q, linked, cond = f.fill(text)
    flags = dict(flags)
    if flags.pop("period", None) == "next":
        cond["period"] = next_month()
    cond.update(flags)
    return {"role": role, "scenario": intent, "template": q, "history": [], "pending": None,
            "gold": _gold(branch, intent, cond, linked), "_keep": _keep(q, linked)}


def ambiguous_q(f: Filler, tpl) -> dict:
    text, clarify = tpl
    q, linked, cond = f.fill(text)
    return {"role": f.rng.choice(["HR", "팀장", "영업·PM"]), "scenario": None, "template": q, "history": [], "pending": None,
            "gold": _gold("AMBIGUOUS", None, cond, linked, clarify), "_keep": _keep(q, linked)}


def out_q(f: Filler, text: str) -> dict:
    q, linked, _ = f.fill(text)
    return {"role": f.rng.choice(["HR", "팀장", "영업·PM"]), "scenario": None, "template": q, "history": [], "pending": None,
            "gold": _gold("OUT_OF_SCOPE", None, {}, linked), "_keep": _keep(q, linked)}


def follow_q(f: Filler, base_tpl, follow_tpl) -> dict:
    base = scenario_q(f, base_tpl)
    text, key = follow_tpl
    q, linked, _ = f.fill(text)
    cond = json.loads(json.dumps(base["gold"]["conditions"]))
    cond.setdefault(key, []).extend(x["id"] for x in linked)
    return {"role": base["role"], "scenario": base["scenario"], "template": q,
            "history": [{"question": base["template"], "conditions": base["gold"]["conditions"]}], "pending": None,
            "gold": _gold("CLEAR", base["scenario"], cond, linked), "_keep": _keep(q, linked)}


def _keep(q: str, linked: list[dict]) -> list[str]:
    """LLM이 바꾸면 안 되는 표기: 연결 표기 + 기간 표현."""
    keep = [x["text"] for x in linked]
    keep += re.findall(r"\d{1,2}월|다음 달|상위 10명", q)
    return keep


def build(set_name: str) -> tuple[list[dict], dict[str, str]]:
    count, seed, profiles, name_seed = SETS[set_name]
    ids = sorted(os.path.basename(p)[:-3] for p in glob.glob(profiles))
    if not ids:
        raise SystemExit(f"프로필이 없음: {profiles}")
    names = make_names(ids, name_seed)
    rng = Random(seed)
    f = Filler(rng, names)
    mix = MIX[set_name]
    qs = []
    for i in range(mix["scenario"]):                         # 틀을 고르게 돌린다
        qs.append(scenario_q(f, T[i % len(T)]))
    for i in range(mix["ambiguous"]):
        qs.append(ambiguous_q(f, AMBIGUOUS[i % len(AMBIGUOUS)]))
    for i in range(mix["out"]):
        qs.append(out_q(f, OUT_OF_SCOPE[i % len(OUT_OF_SCOPE)]))
    for i in range(mix["follow"]):
        qs.append(follow_q(f, FOLLOW_BASE[i % len(FOLLOW_BASE)], FOLLOW[i % len(FOLLOW)]))
    rng.shuffle(qs)
    prefix = "QD" if set_name == "dev" else "QT"
    for n, q in enumerate(qs, 1):
        q["id"] = f"{prefix}{n:03d}"
    return qs, names


# ---------------------------------------------------------------------------
# LLM 말투 변형
# ---------------------------------------------------------------------------

LLM_GUIDE = """너는 회사 인사·프로젝트 관리 챗봇에 사람들이 입력할 질문을 다양한 말투로 바꿔 쓴다.
규칙:
- 뜻, 조건, 대상은 그대로 두고 말투만 바꾼다 (반말·존댓말·짧은 메모체·업무 메신저 말투를 골고루)
- "지킬 표기"에 적힌 문자열은 한 글자도 바꾸지 말고 그대로 넣는다 (띄어쓰기·대소문자·오타 포함)
- 새로운 조건(기간, 인원 수, 기술, 회사 등)을 더하지 않는다
- 질문 하나당 한 문장 또는 두 문장
답은 JSON 객체 하나: {"q1": "바꾼 질문", "q2": "..."}
"""
LLM_CHUNK = 20


def paraphrase(qs: list[dict], use_llm: bool) -> None:
    """LLM 말투 변형. 지킬 표기가 빠지거나 너무 길어지면 틀 문장 그대로."""
    for q in qs:
        q["question"], q["llm"] = q["template"], False
    if not use_llm:
        return
    for start in range(0, len(qs), LLM_CHUNK):
        part = qs[start:start + LLM_CHUNK]
        lines = [f'q{i + 1}: {q["template"]}\n  지킬 표기: {json.dumps(q["_keep"], ensure_ascii=False)}'
                 for i, q in enumerate(part)]
        ans = llm_json(LLM_GUIDE + "\n질문:\n" + "\n".join(lines)) or {}
        for i, q in enumerate(part):
            new = ans.get(f"q{i + 1}")
            if isinstance(new, str) and all(k in new for k in q["_keep"]) and len(new) <= 2.5 * len(q["template"]) + 20:
                q["question"], q["llm"] = nfc(new.strip()), True


# ---------------------------------------------------------------------------
# 확인·저장
# ---------------------------------------------------------------------------

def check(qs: list[dict], std: dict) -> list[str]:
    """정답 ID가 standard에 있는지, 연결 표기가 질문에 그대로 있는지, 분기 값이 맞는지."""
    ids = {x["id"] for sec in SLOT_SECTION.values() for x in std[sec]}
    problems = []
    for q in qs:
        g = q["gold"]
        if g["branch"] not in BRANCHES:
            problems.append(f"{q['id']}: 분기 {g['branch']}")
        for x in g["linked"]:
            if x["text"] not in q["question"]:
                problems.append(f"{q['id']}: 표기 '{x['text']}'가 질문에 없음")
            if x["type"] != "member" and x["id"] not in ids:
                problems.append(f"{q['id']}: 없는 ID {x['id']}")
    return problems


def main() -> None:
    ap = argparse.ArgumentParser(description="챗봇 질문 평가셋 생성")
    ap.add_argument("--set", choices=list(SETS), default="dev")
    ap.add_argument("--out", help="기본: data/questions/<set>.jsonl")
    ap.add_argument("--no-llm", action="store_true", help="LLM 말투 변형 없이 틀 문장 그대로")
    args = ap.parse_args()

    qs, names = build(args.set)
    use_llm = not args.no_llm and bool(env("GENERATOR_LLM_API_KEY"))
    paraphrase(qs, use_llm)
    problems = check(qs, _standard())
    if problems:
        raise SystemExit("평가셋 검사 실패:\n" + "\n".join(problems[:20]))

    out = args.out or os.path.join(ROOT, "data", "questions", f"{args.set}.jsonl")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    keys = ("id", "role", "scenario", "question", "template", "llm", "history", "pending", "gold")
    with open(out, "w", encoding="utf-8") as f:
        for q in qs:
            f.write(json.dumps({k: q[k] for k in keys} | {"asked_at": ASKED_AT}, ensure_ascii=False) + "\n")
    with open(os.path.join(os.path.dirname(out), f"names_{args.set}.yml"), "w", encoding="utf-8") as f:
        f.write("# 가상 프로필 ID → 가짜 이름 (질문 평가셋 전용, 실제 사람 아님)\n")
        yaml.safe_dump(names, f, allow_unicode=True, sort_keys=True)

    by = lambda k: dict(sorted(__import__("collections").Counter(k(q) for q in qs).items(), key=str))
    print(f"{args.set} {len(qs)}개 → {out}")
    print("  분기:", by(lambda q: q["gold"]["branch"]))
    print("  시나리오:", by(lambda q: q["scenario"]))
    print(f"  LLM 말투 변형: {sum(q['llm'] for q in qs)}/{len(qs)} ({'LLM ' + str(env('GENERATOR_LLM_MODEL')) if use_llm else '끔'})")


if __name__ == "__main__":
    main()
