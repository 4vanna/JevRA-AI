"""가상 프로필 생성: standard.yml + variant_rules.yml + variant_seeds.yml → V001.md ~

재생성 (저장소 루트에서):
    python generator/generate.py --count 200 --out data/generated --gold data/gold/gold_normalize.jsonl

시험용 (다른 seed·ID 접두어 T·비공개 별칭 추가, 개발용 정답지에 없던 표기는 unseen: true):
    python generator/generate.py --count 100 --seed 20261117 --prefix T \
        --seeds generator/variant_seeds.yml generator/private/variant_seeds_test.yml \
        --out data/test/profiles --gold data/test/gold_test.jsonl --known-gold data/gold/gold_normalize.jsonl

- 난수는 variant_rules.yml의 meta.seed로 고정한다 (--seed로 바꿈). 입력 파일과 --count가 같으면 결과도 같다.
- 정답지는 생성한 프로필을 src/preprocess로 다시 처리해 mention_id마다 정답 ID·적용 규칙·난이도를 붙인다.
  전처리가 mention으로 만들지 않는 조각(직책만 있는 칸)은 mention_id 없이 남긴다.
- 생성 기준은 Confluence 「데이터 정리」 페이지와 generator/생성기준.md를 따른다.
"""
from __future__ import annotations

import argparse
import calendar
import collections
import json
import math
import os
import re
import statistics
import sys
import unicodedata
from dataclasses import dataclass, field
from datetime import date, timedelta
from random import Random

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src", "preprocess"))
from parser import parse_profile  # noqa: E402
from preprocess import base_item, make_key, preprocess_client, preprocess_profile, preprocess_project, preprocess_skill  # noqa: E402

# 정답지를 mention에 맞출 때 쓰는 칸별 비교 키: 전처리가 mention key를 만드는 함수와 같게
# (기술은 버전을, 고객사·발급기관은 법인 표기를, 프로젝트는 사업 코드를 키에서 뺀다)
MENTION_KEY = {"project": lambda r: preprocess_project(r)["key"], "skills": lambda r: preprocess_skill(r)["key"], "client": lambda r: preprocess_client(r)["key"],
               "cert_issuer": lambda r: preprocess_client(r)["key"]}

BASE_DATE = date(2026, 10, 31)          # 기준일: 기준 연도 2026년, 진행 중인 이력의 끝
BASE_MONTH = BASE_DATE.strftime("%Y-%m")
LEVEL_RANK = {"easy": 1, "medium": 2, "hard": 3}
SEED_RULE = "SEED"

# 같은 값에서 다른 규칙보다 먼저 적용해야 하는 규칙 (표기 전체를 바꾸는 것)
REPLACE_FIRST = {"CL-ABBR", "CL-LANG", "SK-SHORT", "SK-LANG", "SK-TRUNC", "RL-ENGLISH", "RL-FREE",
                 "CT-ABBR", "CT-LANG", "CT-PAREN", "IS-ABBR", "IS-LANG", "PJ-YEARLY-OPS"}
# 전처리가 칸 안 값을 나누는 구분자 (src/preprocess/preprocess.py와 같게)
CELL_SEPARATORS = {"skill": r"[,;·/]|\s&\s", "client": r"\s/\s", "role": r"[,/;]"}
# 역할 칸 전체에 적용하는 규칙. 표기 변형 단계에서는 뽑지 않는다
ROLE_CELL_RULES = {"RL-COMBO", "RL-DETAIL", "RL-DESCRIPTION", "RL-RANK-ONLY", "RL-UNKNOWN"}
PERIOD_GROUPS = [("최근 5년", 2021), ("5~10년 전", 2016), ("10년 이전", 0)]


# ---------------------------------------------------------------------------
# 입력
# ---------------------------------------------------------------------------

def load_yaml(*parts: str) -> dict:
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
        return yaml.safe_load(f)


def nfc(text: str) -> str:
    return unicodedata.normalize("NFC", str(text)).strip()


def validate_seeds(seeds: dict, std: dict, rules: dict) -> None:
    """버전·필수 필드·ID 존재·규칙 ID·다른 ID와의 충돌·공급사 이름 충돌을 확인한다."""
    errors = []
    if seeds.get("schema_version") != 1:
        errors.append("schema_version이 1이 아님")
    rule_ids = {r["id"] for sec in ("client", "project", "skill", "role", "certification", "cert_issuer")
                for r in rules[sec]}
    vendors = {make_key(s["name"]): s["id"] for s in std["skill"] if s["kind"] == "기술 공급사·제품군"}
    seen: dict[tuple, str] = {}
    for i, a in enumerate(seeds["aliases"]):
        etype, sid, alias = a.get("entity_type"), a.get("standard_id"), a.get("alias")
        if etype not in std or not alias or not str(alias).strip():
            errors.append(f"{i}: 필드 누락 {a}")
            continue
        names = {r["id"]: r["name"] for r in std[etype]}
        if sid not in names:
            errors.append(f"{etype} {sid}: standard에 없음")
            continue
        if a.get("rule") and a["rule"] not in rule_ids:
            errors.append(f"{etype} {sid} '{alias}': 없는 규칙 {a['rule']}")
        key = make_key(alias)
        if seen.get((etype, key), sid) != sid:
            errors.append(f"{etype} '{alias}': {seen[(etype, key)]}와 {sid}에 중복")
        seen[(etype, key)] = sid
        if etype == "skill" and vendors.get(key, sid) != sid:
            errors.append(f"skill {sid} '{alias}': 공급사 {vendors[key]} 이름과 겹침")
    if errors:
        raise SystemExit("별칭 파일(--seeds) 검증 실패:\n  " + "\n  ".join(errors))


# ---------------------------------------------------------------------------
# 표기 변형
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Form:
    text: str
    rules: tuple[str, ...]
    gold: str                    # 표준 ID 또는 HR_REVIEW:… / EXCLUDED


RULE_LEVEL: dict[str, str] = {SEED_RULE: "hard"}

YEAR_TOKEN = re.compile(r"((?:19|20)\d{2})년")
STAGE_TOKEN = re.compile(r"(\d)차")
TYPE_WORDS = ["유지보수", "유지관리", "고도화", "구축", "운영"]
ROMAN = ["", "I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX"]
PJ_LANG = {"플랫폼": "Platform", "데이터": "Data", "허브": "Hub", "포털": "Portal", "시스템": "System",
           "관리": "Management", "통합": "Integrated", "서비스": "Service", "고객": "Customer",
           "품질": "Quality", "정산": "Settlement", "인프라": "Infra", "클라우드": "Cloud"}
PJ_EXPAND = {"AI": "Artificial Intelligence", "OSS": "Operation Support System", "ERP": "Enterprise Resource Planning",
             "CRM": "Customer Relationship Management", "SCM": "Supply Chain Management", "IT": "Information Technology",
             "MES": "Manufacturing Execution System", "ITS": "Intelligent Transport System"}


def _year_fmt(rng: Random, year: int) -> str:
    return rng.choice([f"{year}년", f"{year % 100:02d}년", f"'{year % 100:02d}년", f"‘{year % 100:02d}년"])


def _drop_word(text: str, word: str) -> str:
    return re.sub(r"\s+", " ", text.replace(word, " ")).strip(" _-")


def _seed(rule: str):
    """단어 대응표가 필요한 규칙: variant_seeds.yml에서 rule이 같은 항목을 고른다."""
    def apply(rng, text, ctx):
        options = ctx["seeds"].get(rule, [])
        return rng.choice(options) if options else None
    return apply


def _ambiguous(ctx, kind: str, base: str) -> None:
    """빼고 나면 같은 이름이 2개 이상 → 판단 불가 (HR_REVIEW:UNDECIDABLE)."""
    if len(ctx["project_keys"][kind].get(make_key(base), ())) > 1:
        ctx["gold"] = "HR_REVIEW:UNDECIDABLE"


# 고객사 ------------------------------------------------------------------

LEGAL_TAG = re.compile(r"\(주\)|㈜|주식회사")


def cl_legal(rng, text, ctx):
    if not ctx["company"] or LEGAL_TAG.search(text):
        return None
    return rng.choice(["(주){}", "{}(주)", "㈜{}", "주식회사 {}", "{} 주식회사"]).format(text)


def cl_abbr(rng, text, ctx):
    return ctx["rec"].get("english_abbreviation") or None


# 띄어 쓸 수 있는 자리: 앞쪽 지역·기관 머리말 뒤, 뒤쪽 업종·기관 꼬리말 앞 (단어 한가운데는 자르지 않는다)
SPACE_HEADS = ["한국", "국민", "대구광역시", "서울특별시", "제주특별자치도"]
SPACE_TAILS = ["건강보험공단", "연금공단", "교통공사", "도로공사", "철도공사", "전력공사", "토지주택공사", "공단", "공사",
               "재단", "평가원", "정보원", "진흥원", "기술원", "심사평가원", "건설본부", "증권", "은행", "해상", "반도체",
               "엔지니어링", "테크", "테크놀러지", "로직스", "교육", "여행", "투어", "코퍼레이션", "하이텍", "시스템스",
               "텔레콤", "브로드밴드", "하이닉스", "이노베이션", "플래닛", "스퀘어", "클라우드", "뱅크", "페이"]


def cl_space(rng, text, ctx):
    if " " in text:
        return text.replace(" ", "")
    cuts = {m.start() for m in re.finditer(r"(?<=[A-Za-z0-9])(?=[가-힣])|(?<=[가-힣])(?=[A-Za-z])", text)}
    cuts |= {len(h) for h in SPACE_HEADS if text.startswith(h) and len(text) > len(h) + 1}
    cuts |= {len(text) - len(t) for t in SPACE_TAILS if text.endswith(t) and len(text) > len(t) + 1}
    if not cuts:
        return None
    i = rng.choice(sorted(cuts))
    return text[:i] + " " + text[i:]


def cl_lang(rng, text, ctx):
    core = re.sub(r"\s*주식회사\s*", "", ctx["rec"].get("legal_name") or "").strip()
    return core if core and core != ctx["rec"]["name"] else None


def cl_paren(rng, text, ctx):
    """법인 표기의 괄호 위치·형태만 바꾼다. 법인 표기가 없으면 괄호형으로 하나 붙인다."""
    if not ctx["company"]:
        return None
    if "(주)" in text:
        return text.replace("(주)", rng.choice(["( 주 )", "[주]", "(주) "]), 1).strip()
    if LEGAL_TAG.search(text):
        return None
    return rng.choice([f"{text} (주)", f"( 주 ){text}", f"[주]{text}"])


def cl_site(rng, text, ctx):
    site = rng.choice(["본사", "IT팀", "정보전략팀", "전산실", "서울사옥", "대전사업장"])
    return rng.choice([f"{text} {site}", f"{text}{site}"])


# 프로젝트 ----------------------------------------------------------------

def pj_year_prefix(rng, text, ctx):
    return None if YEAR_TOKEN.search(text) else f"{_year_fmt(rng, ctx['rec']['project_year'])} {text}"


def pj_year_format(rng, text, ctx):
    m = YEAR_TOKEN.search(text)
    if not m:
        return None
    new = _year_fmt(rng, int(m.group(1)))
    return text.replace(m.group(0), new, 1) if new != m.group(0) else None


def pj_client_abbr(rng, text, ctx):
    client = ctx["client"]
    abbr = client and client.get("english_abbreviation")
    return text.replace(client["name"], abbr, 1) if abbr and text.startswith(client["name"]) else None


def pj_suffix(rng, text, ctx):
    return text + rng.choice(["_분석설계", "_개발", "-WF1팀", "_SFDC", "_인터페이스", "-1팀"])


def pj_order(rng, text, ctx):
    client = ctx["client"]
    if not client or not text.startswith(client["name"] + " "):
        return None
    rest = text[len(client["name"]):].strip()
    return rng.choice([f"{rest}({client['name']})", f"[{client['name']}] {rest}"])


def pj_space(rng, text, ctx):
    spaces = [m.start() for m in re.finditer(" ", text)]
    if spaces and rng.random() < 0.6:
        i = rng.choice(spaces)
        return text[:i] + text[i + 1:]
    swapped = re.sub(r"[A-Za-z]+", lambda m: m.group(0).swapcase(), text)
    return swapped if swapped != text else None


def pj_slang(rng, text, ctx):
    if "차세대 시스템" in text and rng.random() < 0.5:
        return text.replace("차세대 시스템", "차세대")
    return text + rng.choice([" PJT", " 프로젝트", " PRJ"])


def pj_lang(rng, text, ctx):
    words = [w for w in PJ_LANG if w in text]
    if not words:
        return None
    w = rng.choice(words)
    return text.replace(w, PJ_LANG[w], 1)


def pj_type_synonym(rng, text, ctx):
    if "유지보수" in text:
        return text.replace("유지보수", "MA", 1)
    return None


def pj_year_drop(rng, text, ctx):
    m = YEAR_TOKEN.search(text)
    if not m:
        return None
    _ambiguous(ctx, "no_year", ctx["rec"]["name"])
    return _drop_word(text, m.group(0))


def pj_partial(rng, text, ctx):
    client = ctx["client"]
    if not client or not text.startswith(client["name"]):
        return None
    _ambiguous(ctx, "no_client", ctx["rec"]["name"])
    return text[len(client["name"]):].strip()


def pj_code(rng, text, ctx):
    return f"{text}_{ctx['rec']['project_year']}{rng.randint(1000, 9999)}"


def pj_type_drop(rng, text, ctx):
    words = [w for w in TYPE_WORDS if w in text]
    if not words:
        return None
    _ambiguous(ctx, "no_type", ctx["rec"]["name"])
    return _drop_word(text, words[0])


def pj_contract_word(rng, text, ctx):
    for word, longer in (("유지보수", "유지보수 용역계약"), ("기술지원", "기술지원용역"), ("운영", "운영 용역")):
        if text.endswith(word):
            return text + longer[len(word):]
    return None


def pj_stage_format(rng, text, ctx):
    m = STAGE_TOKEN.search(text)
    if not m:
        return None
    n = int(m.group(1))
    return text.replace(m.group(0), rng.choice([f"{n}단계", f"Ph{n}", f"Phase {ROMAN[n]}"]), 1)


def pj_expand(rng, text, ctx):
    words = [w for w in PJ_EXPAND if re.search(rf"(?<![A-Za-z]){w}(?![A-Za-z])", text)]
    if not words:
        return None
    w = rng.choice(words)
    return re.sub(rf"(?<![A-Za-z]){w}(?![A-Za-z])", f"{w}({PJ_EXPAND[w]})", text, count=1)


def pj_dup_word(rng, text, ctx):
    m = YEAR_TOKEN.search(text)
    word = m.group(0) if m else text.split(" ")[0]
    return text.replace(word, f"{word} {word}", 1)


def pj_typo(rng, text, ctx):
    if "네트워크" in text:
        return text.replace("네트워크", "네트웍크", 1)
    words = text.split(" ")
    if len(words) < 3:
        return None
    i = rng.randrange(len(words) - 1)
    joiner = rng.choice(["", "/"])
    return " ".join(words[:i] + [words[i] + joiner + words[i + 1]] + words[i + 2:])


def pj_yearly_ops(rng, text, ctx):
    rec = ctx["rec"]
    core = rec["name"]
    if ctx["client"]:
        core = core.replace(ctx["client"]["name"], "")
    core = YEAR_TOKEN.sub("", core)
    for w in TYPE_WORDS:
        core = core.replace(w, "")
    words = [w for w in re.sub(r"\d차", "", core).split() if w]
    core = "".join(words[:2])                              # 핵심 단어 2개까지 (글자 수로 자르지 않는다)
    return f"{rec['project_year']}년_{core}운영{rng.randint(1, 9)}" if core else None


# 기술 ---------------------------------------------------------------------

def sk_case(rng, text, ctx):
    abbr = ctx["seeds"].get("SK-CASE")
    if abbr and rng.random() < 0.5:
        return rng.choice(abbr)
    out = rng.choice([text.upper(), text.lower(), text.capitalize()])
    return out if out != text else None


def sk_join(rng, text, ctx):
    return re.sub(r"[\s\-]", "", text).lower() if re.search(r"[\s\-]", text) else None


# 버전을 붙여 쓰는 종류만, 종류에 맞는 버전 표기로
SK_VERSIONS = {"프로그래밍 언어": ["8", "11", "17", "3"], "데이터베이스·검색": ["11g", "12c", "19c", "8.0", "13"],
               "운영체제·인프라·가상화": ["7", "8", "2016", "2019"], "백엔드·프레임워크": ["4", "5", "2.x", "3.x"],
               "기업용 솔루션·미들웨어": ["8", "9", "10", "12c"]}


def sk_version(rng, text, ctx):
    versions = SK_VERSIONS.get(ctx["rec"]["kind"])
    return f"{text} {rng.choice(versions)}" if versions else None


def sk_symbol(rng, text, ctx):
    for sym in ("++", "#"):
        if sym in text:
            return text.replace(sym, " " + sym, 1)
    return None


def sk_encoding(rng, text, ctx):
    if "#" not in text:
        return None
    out = text.replace("#", "&#35")
    return out.lower() if rng.random() < 0.5 else out


def sk_paren(rng, text, ctx):
    pairs = ctx["seeds"].get("SK-SHORT", []) + ctx["seeds"].get("SK-CASE", [])
    if not pairs:
        return None
    other = rng.choice(pairs)
    return rng.choice([f"{text}({other})", f"{other} ({text})"])


def sk_typo(rng, text, ctx):
    words = [w for w in re.findall(r"[A-Za-z]{5,}", text)]
    if not words:
        return None
    w = rng.choice(words)
    i = rng.randrange(1, len(w) - 1)
    typo = w[:i] + w[i + 1:] if rng.random() < 0.5 else w[:i - 1] + w[i] + w[i - 1] + w[i + 1:]
    return text.replace(w, typo, 1)


# 역할 (표기 하나) ----------------------------------------------------------

def _latin_role(text: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z/]{2,4}", text))


def rl_modifier(rng, text, ctx):
    seeded = ctx["seeds"].get("RL-MODIFIER")
    if seeded and rng.random() < 0.5:
        return rng.choice(seeded)
    if not _latin_role(text):
        return None
    mod = rng.choice(["총괄", "운영", "수행", "Infra", "개발", "프로젝트", "인프라"])
    return rng.choice([f"{mod} {text}", f"{mod}{text}"])


def rl_case(rng, text, ctx):
    if not _latin_role(text):
        return None
    return rng.choice([text.lower(), text.capitalize()])


def rl_suffix(rng, text, ctx):
    return rng.choice([f"{text}담당", f"{text} 역할"])


def rl_rank(rng, text, ctx):
    return f"{rng.choice(['수석', '책임', '선임'])} {text}"


# 자격명·발급기관 ------------------------------------------------------------

def ct_paren(rng, text, ctx):
    seeded = ctx["seeds"].get("CT-PAREN")
    if seeded and rng.random() < 0.6:
        return rng.choice(seeded)
    m = re.match(r"^(.*?)\s*\(([^)]*)\)\s*(.*)$", text)
    return (m.group(1) + (" " + m.group(3) if m.group(3) else "")).strip() if m else None


def ct_space(rng, text, ctx):
    m = re.search(r"(?<=[가-힣])(산업기사|기사|기술사|\d급)$", text)
    if m:
        return text[:m.start()] + " " + text[m.start():]
    if " - " in text:
        return text.replace(" - ", "-")
    if "+" in text:
        return re.sub(r"\s*\+\s*", " + ", text) if " + " not in text else text.replace(" + ", "+")
    return None


def ct_case(rng, text, ctx):
    if not re.search(r"[A-Za-z]{3,}", text):
        return None
    out = rng.choice([text.lower(), text.upper(), text.title()])
    return out if out != text else None


def ct_version_format(rng, text, ctx):
    m = re.fullmatch(r"OCP-DBA (\w+)", text)
    return rng.choice([f"OCP DBA {m.group(1)}", f"OCP({m.group(1)})"]) if m else None


def ct_typo(rng, text, ctx):
    for a, b in (("Certificate", "Certification"), ("Solutions", "Solution"), ("Solution", "Solutions")):
        if a in text:
            return text.replace(a, b, 1)
    return None


def is_case(rng, text, ctx):
    if not re.search(r"[A-Za-z]{3,}", text):
        return None
    out = rng.choice([text.upper(), text.lower(), text.capitalize()])
    return out if out != text else None


# 회사인 발급기관만 법인 표기를 붙인다 (공공기관·협회·재단 제외)
COMPANY_ISSUERS = {"CI19", "CI20", "CI21", "CI22", "CI23", "CI26", "CI27", "CI28", "CI29", "CI30", "CI31",
                   "CI32", "CI33", "CI34", "CI35", "CI36", "CI37", "CI39"}


def is_legal(rng, text, ctx):
    if ctx["rec"]["id"] not in COMPANY_ISSUERS:
        return None
    if re.fullmatch(r"[A-Za-z .\-]+", text):
        return text + rng.choice([" Inc.", " Corporation", " Systems"])
    return f"(주){text}"


TRANSFORMS = {
    "CL-LEGAL": cl_legal, "CL-ABBR": cl_abbr, "CL-SPACE": cl_space, "CL-LANG": cl_lang,
    "CL-PAREN": cl_paren, "CL-SITE": cl_site,
    "PJ-YEAR-PREFIX": pj_year_prefix, "PJ-YEAR-FORMAT": pj_year_format, "PJ-CLIENT-ABBR": pj_client_abbr,
    "PJ-SUFFIX": pj_suffix, "PJ-ORDER": pj_order, "PJ-SPACE": pj_space, "PJ-SLANG": pj_slang,
    "PJ-LANG": pj_lang, "PJ-TYPE-SYNONYM": pj_type_synonym, "PJ-YEAR-DROP": pj_year_drop,
    "PJ-PARTIAL": pj_partial, "PJ-CODE": pj_code, "PJ-TYPE-DROP": pj_type_drop,
    "PJ-CONTRACT-WORD": pj_contract_word, "PJ-STAGE-FORMAT": pj_stage_format, "PJ-EXPAND": pj_expand,
    "PJ-DUP-WORD": pj_dup_word, "PJ-TYPO": pj_typo, "PJ-YEARLY-OPS": pj_yearly_ops,
    "SK-CASE": sk_case, "SK-SHORT": _seed("SK-SHORT"), "SK-JOIN": sk_join, "SK-LANG": _seed("SK-LANG"),
    "SK-VERSION": sk_version, "SK-SYMBOL": sk_symbol, "SK-ENCODING": sk_encoding, "SK-PAREN": sk_paren,
    "SK-TYPO": sk_typo, "SK-TRUNC": _seed("SK-TRUNC"),
    "RL-MODIFIER": rl_modifier, "RL-ENGLISH": _seed("RL-ENGLISH"), "RL-CASE": rl_case,
    "RL-SUFFIX": rl_suffix, "RL-RANK": rl_rank, "RL-FREE": _seed("RL-FREE"),
    "CT-ABBR": _seed("CT-ABBR"), "CT-SPACE": ct_space, "CT-PAREN": ct_paren, "CT-CASE": ct_case,
    "CT-LANG": _seed("CT-LANG"), "CT-VERSION-FORMAT": ct_version_format, "CT-TYPO": ct_typo,
    "IS-ABBR": _seed("IS-ABBR"), "IS-LANG": _seed("IS-LANG"), "IS-CASE": is_case, "IS-LEGAL": is_legal,
}

# 조건부 규칙(when)의 조건
WHEN = {"PJ-YEARLY-OPS": lambda ctx: ctx["rec"]["business_type"] == "운영"}


class Variants:
    """표준값 하나에 쓸 표기 목록(1~N개)을 만들고, 행마다 그중 하나를 고른다."""

    def __init__(self, rng: Random, std: dict, rules: dict, seeds: dict):
        self.rng = rng
        self.std = std
        self.rules = rules
        self.max_rules = rules["meta"]["max_rules_per_value"]
        self.seeds = collections.defaultdict(lambda: collections.defaultdict(list))   # (etype, sid) → rule → [alias]
        for a in seeds["aliases"]:
            self.seeds[(a["entity_type"], a["standard_id"])][a.get("rule") or SEED_RULE].append(nfc(a["alias"]))
        self.forms: dict[tuple, list[Form]] = {}
        self.names = {etype: {r["id"]: r["name"] for r in std[etype]}
                      for etype in ("client", "project", "skill", "role", "certification", "cert_issuer")}
        self.taken: dict[str, dict[str, str]] = collections.defaultdict(dict)   # etype → 비교 키 → ID
        for etype in ("client", "project", "skill", "role", "certification", "cert_issuer"):
            for r in std[etype]:
                self.taken[etype][make_key(r["name"])] = r["id"]
        for s in std["skill"]:
            if s["kind"] == "기술 공급사·제품군":
                self.taken["skill"][make_key(s["name"])] = s["id"]
        self.clients = {c["id"]: c for c in std["client"]}
        self.final_client = {}
        for pc in std["project_client"]:
            if pc["relationship_kind"] == "FINAL_CUSTOMER":
                self.final_client.setdefault(pc["project_id"], pc["client_id"])
        self.project_keys = self._project_keys()

    def _project_keys(self) -> dict:
        """연도·사업 유형·고객사를 뺀 이름 → 프로젝트 ID들 (빼고 나서 겹치면 판단 불가)."""
        keys = {"no_year": collections.defaultdict(set), "no_type": collections.defaultdict(set),
                "no_client": collections.defaultdict(set)}
        for p in self.std["project"]:
            name = p["name"]
            keys["no_year"][make_key(YEAR_TOKEN.sub("", name))].add(p["id"])
            keys["no_type"][make_key(next((_drop_word(name, w) for w in TYPE_WORDS if w in name), name))].add(p["id"])
            client = self.clients.get(self.final_client.get(p["id"]))
            if client and name.startswith(client["name"]):
                keys["no_client"][make_key(name[len(client["name"]):])].add(p["id"])
        return keys

    def _ctx(self, etype: str, rec: dict) -> dict:
        ctx = {"rec": rec, "seeds": self.seeds[(etype, rec["id"])], "gold": rec["id"],
               "project_keys": self.project_keys, "client": None,
               "company": "주식회사" in (rec.get("legal_name") or "")}
        if etype == "project":
            ctx["client"] = self.clients.get(self.final_client.get(rec["id"]))
        return ctx

    def _draw(self, etype: str, rec: dict) -> Form:
        """규칙마다 prob로 독립 추첨, 일반 규칙은 최대 max_rules개, when 규칙은 조건이 맞을 때만."""
        rng = self.rng
        ctx = self._ctx(etype, rec)
        section = [r for r in self.rules[etype] if r["id"] not in ROLE_CELL_RULES]
        hits = [r["id"] for r in section if "when" not in r and rng.random() < r["prob"]]
        if len(hits) > self.max_rules:
            hits = rng.sample(hits, self.max_rules)
        hits += [r["id"] for r in section if "when" in r and WHEN[r["id"]](ctx) and rng.random() < r["prob"]]
        hits.sort(key=lambda r: r not in REPLACE_FIRST)
        text, applied = rec["name"], []
        for rule in hits:
            out = TRANSFORMS[rule](rng, text, ctx)
            if out and nfc(out) != text:
                text, applied = nfc(out), applied + [rule]
        return Form(text, tuple(applied), ctx["gold"])

    def _usable(self, etype: str, form: Form, sid: str) -> bool:
        """다른 ID의 표기와 겹치거나, 전처리가 칸을 쪼개는 구분자가 새로 생기면 버린다 (oraclepl/sql)."""
        owner = self.taken[etype].get(make_key(form.text))
        sep = CELL_SEPARATORS.get(etype)
        if sep and re.search(sep, form.text) and not re.search(sep, self.names[etype][sid]):
            return False
        return bool(make_key(form.text)) and owner in (None, sid)

    def forms_for(self, etype: str, rec: dict, n_range: tuple[int, int]) -> list[Form]:
        key = (etype, rec["id"])
        if key in self.forms:
            return self.forms[key]
        candidates: dict[str, Form] = {}
        for _ in range(12):
            form = self._draw(etype, rec)
            if form.text not in candidates and self._usable(etype, form, rec["id"]):
                candidates[form.text] = form
        # 순수 seed는 완성 표기 하나로 쓴다. 규칙 결과와 겹치면 뺀다
        for alias in self.seeds[key].get(SEED_RULE, []):
            form = Form(alias, (SEED_RULE,), rec["id"])
            if alias not in candidates and self._usable(etype, form, rec["id"]):
                candidates[alias] = form
        pool = list(candidates.values()) or [Form(rec["name"], (), rec["id"])]
        n = min(len(pool), self.rng.randint(*n_range))
        chosen = self.rng.sample(pool, n)
        for f in chosen:
            if f.gold == rec["id"]:
                self.taken[etype].setdefault(make_key(f.text), rec["id"])
        self.forms[key] = chosen
        return chosen

    def pick(self, etype: str, rec: dict, n_range: tuple[int, int]) -> Form:
        return self.rng.choice(self.forms_for(etype, rec, n_range))


# ---------------------------------------------------------------------------
# 구성원·프로젝트 배정
# ---------------------------------------------------------------------------

@dataclass
class Participation:
    project: dict
    start: date
    end: date | None             # None = 진행 중 (종료일 칸 `현재`)


@dataclass
class Person:
    pid: str
    quota: int
    rows: list[Participation] = field(default_factory=list)


def _months(start: str, end: str) -> list[str]:
    y, m = map(int, start.split("-"))
    out = []
    while f"{y:04d}-{m:02d}" <= end:
        out.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def _day(rng: Random, month: str, last: bool = False) -> date:
    y, m = map(int, month.split("-"))
    days = calendar.monthrange(y, m)[1]
    return date(y, m, days if last and rng.random() < 0.5 else rng.randint(1, min(days, 28)))


def _clamp(v: float, lo: int, hi: int) -> int:
    return max(lo, min(hi, int(round(v))))


def _weighted_order(rng: Random, items: list, weights: list[float]) -> list:
    """가중치 비복원 추출 순서 (Efraimidis–Spirakis)."""
    keyed = [(rng.random() ** (1.0 / w), i) for i, w in enumerate(weights) if w > 0]
    return [items[i] for _, i in sorted(keyed, reverse=True)]


def assign_projects(rng: Random, std: dict, people: list[Person], top_clients: set[str],
                    seeded_projects: set[str], final_client: dict) -> tuple[set[str], set[str]]:
    """공동 프로젝트(2~30명, 일부 50명 이상)를 먼저 채우고 남은 행은 단독 프로젝트로 채운다.
    공동:단독 프로젝트 수 비율은 약 24:76, 고객사 행의 60%는 상위 15곳에 배정한다."""
    projects = [p for p in std["project"] if p["contract_start"] <= BASE_MONTH]
    pools = {True: [], False: []}                 # 상위 15곳 프로젝트 / 나머지, 각각 무작위 순서
    for p in rng.sample(projects, len(projects)):
        pools[final_client.get(p["id"]) in top_clients].append(p)
    for pool in pools.values():
        pool.sort(key=lambda p: p["id"] not in seeded_projects)    # seed가 있는 프로젝트는 공동 후보 맨 앞
    used: set[str] = set()
    rows = {True: 0, False: 0}
    total = sum(p.quota for p in people)

    def next_project(n_rows: int) -> dict:
        """상위 15곳 행이 전체의 60%에 이를 때까지 상위 프로젝트를, 그 뒤로는 나머지를 고른다.
        상위 프로젝트는 476개뿐이라 참여자가 많은 공동 프로젝트에 먼저 쓴다."""
        want_top = rows[True] + n_rows <= 0.6 * total
        for top in (want_top, not want_top):
            pool = pools[top]
            while pool and pool[0]["id"] in used:
                pool.pop(0)
            if pool:
                project = pool.pop(0)
                used.add(project["id"])
                rows[top] += n_rows
                return project
        project = rng.choice(projects)            # 프로젝트가 모자라면 이미 쓴 것을 다시 쓴다
        rows[final_client.get(project["id"]) in top_clients] += n_rows
        return project

    shared_ids: set[str] = set()
    shared_rows = 0
    while True:
        solo_est = total - shared_rows
        if len(shared_ids) >= 0.24 * (len(shared_ids) + solo_est) and not (seeded_projects - shared_ids):
            break
        k = rng.randint(50, 60) if rng.random() < 0.03 else min(30, 2 + int(rng.expovariate(1 / 3)))
        open_people = [p for p in people if p.quota > len(p.rows)]
        if len(open_people) < 2:
            break
        members = _weighted_order(rng, open_people, [p.quota - len(p.rows) for p in open_people])[:k]
        if seeded_projects - shared_ids:
            project = next(p for top in (True, False) for p in pools[top] if p["id"] in seeded_projects - shared_ids)
            pools[final_client.get(project["id"]) in top_clients].remove(project)
            used.add(project["id"])
            rows[final_client.get(project["id"]) in top_clients] += len(members)
        else:
            project = next_project(len(members))
        _place_shared(rng, project, members)
        shared_ids.add(project["id"])
        shared_rows += len(members)

    solo_ids: set[str] = set()
    for person in people:
        while len(person.rows) < person.quota:
            project = next_project(1)
            person.rows.append(_place(rng, project, None))
            solo_ids.add(project["id"])
    return shared_ids, solo_ids - shared_ids


def _contract_months(project: dict) -> list[str]:
    return _months(project["contract_start"], min(project["contract_end"] or BASE_MONTH, BASE_MONTH))


def _place(rng: Random, project: dict, anchor: str | None) -> Participation:
    """개인 수행 기간: 계약 기간 안. 공동 프로젝트는 anchor 달을 모두 포함해 기간이 겹친다."""
    months = _contract_months(project)
    if anchor is None:
        i = rng.randrange(len(months))
        j = rng.randrange(i, len(months))
    else:
        a = months.index(anchor)
        i, j = rng.randint(0, a), rng.randint(a, len(months) - 1)
    start = _day(rng, months[i])
    end = _day(rng, months[j], last=True)
    if end < start:
        end = start
    ongoing = project["contract_end"] is None and j == len(months) - 1 and rng.random() < 0.6
    return Participation(project, start, None if ongoing else end)


def _place_shared(rng: Random, project: dict, members: list[Person]) -> None:
    anchor = rng.choice(_contract_months(project))
    for person in members:
        person.rows.append(_place(rng, project, anchor))


# ---------------------------------------------------------------------------
# 프로필 작성
# ---------------------------------------------------------------------------

def esc(text) -> str:
    return str(text if text is not None else "").replace("|", "\\|").replace("\n", "<br>")


def row(cells: list) -> str:
    return "| " + " | ".join(esc(c) for c in cells) + " |"


def table(header: list[str], rows: list[list]) -> list[str]:
    return [row(header), "| " + " | ".join("---" for _ in header) + " |"] + [row(r) for r in rows]


def ym_text(months: int) -> str:
    return f"{months // 12}년 {months % 12}개월"


def rand_date(rng: Random, lo: date, hi: date) -> date:
    if hi <= lo:
        return lo
    return lo + timedelta(days=rng.randrange((hi - lo).days + 1))


class Writer:
    """구성원 한 명의 Markdown과 정답 기록(trace)을 만든다."""

    def __init__(self, rng: Random, std: dict, rules: dict, variants: Variants, idx: dict, stats: collections.Counter):
        self.rng, self.std, self.rules, self.v, self.idx, self.stats = rng, std, rules, variants, idx, stats
        self.forms = rules["forms"]
        blanks = rules["blanks"]
        self.blank_prob = {"project": blanks["project"], "client": blanks["client"], "skills": blanks["skill"],
                           "role": blanks["role"], "domain": 0.036}   # 도메인은 첨부 표 값 (YAML blanks에 없음)
        self.placeholders = list(blanks["placeholders"].items())
        self.lines: list[str] = []
        self.trace: list[dict] = []
        self.file_id = ""

    # 공통 ----------------------------------------------------------------
    def add(self, *lines: str) -> None:
        self.lines.extend(lines)

    def gold(self, field: str, line: int, raw: str, gold: str | list[str], rules=(), fragment: int = 0) -> None:
        levels = [RULE_LEVEL.get(r) for r in rules if RULE_LEVEL.get(r)]
        self.trace.append({"file_id": self.file_id, "line": line, "field": field, "fragment": fragment,
                           "raw": raw, "gold": gold, "rules": list(rules),
                           "level": max(levels, key=LEVEL_RANK.get) if levels else None})

    def blank(self, column: str) -> str | None:
        """빈칸이면 자리표시(25%) 또는 빈 문자열, 아니면 None."""
        if self.rng.random() >= self.blank_prob[column]:
            return None
        self.stats[f"빈칸:{column}"] += 1
        if self.rng.random() < self.rules["blanks"]["placeholder_share"]:
            self.stats[f"자리표시:{column}"] += 1
            values, weights = zip(*self.placeholders)
            return self.rng.choices(values, weights)[0]
        return ""

    # 프로젝트 행 칸 ------------------------------------------------------
    def project_cell(self, part: Participation, shared: bool) -> tuple[str, list]:
        rng = self.rng
        n_range = tuple(self.forms["project_shared" if shared else "project_solo"][k] for k in ("min", "max"))
        form = self.v.pick("project", part.project, n_range)
        text, gold, rules = form.text, form.gold, list(form.rules)
        m = YEAR_TOKEN.search(text)
        if m and rng.random() < self._row_prob("ROW-YEAR-CONFLICT"):
            years = {part.start.year, (part.end or BASE_DATE).year}
            wrong = min(years) - rng.randint(2, 5)
            text = text.replace(m.group(1), str(wrong), 1)
            gold, rules = "HR_REVIEW:UNDECIDABLE", rules + ["ROW-YEAR-CONFLICT"]
        return text, [(text, gold, rules)]

    def _row_prob(self, rule_id: str) -> float:
        return next(r["prob"] for r in self.rules["row"] if r["id"] == rule_id)

    def client_cell(self, project: dict) -> tuple[str, list]:
        rng, idx = self.rng, self.idx
        crange = (self.forms["client"]["min"], self.forms["client"]["max"])
        if project["is_internal"]:
            form = self.v.pick("client", idx["client"]["C80"], crange)
            return form.text, [(form.text, "EXCLUDED", list(form.rules) + ["ROW-INTERNAL"])]
        links = idx["project_client"][project["id"]]
        final = [c for c, kind in links if kind == "FINAL_CUSTOMER"]
        contract = [c for c, kind in links if kind == "CONTRACTING_PARTY"]
        if contract and rng.random() < self._row_prob("ROW-CONTRACT"):
            form = self.v.pick("client", idx["client"][contract[0]], crange)
            return form.text, [(form.text, "HR_REVIEW:UNDECIDABLE", list(form.rules) + ["ROW-CONTRACT"])]
        if contract:
            parts = [self.v.pick("client", idx["client"][c], crange) for c in (final[0], contract[0])]
            return " / ".join(p.text for p in parts), [(p.text, p.gold, list(p.rules) + ["ROW-MULTI-CLIENT"]) for p in parts]
        client = idx["client"][final[0]]
        siblings = [c for c in idx["group"].get(client.get("group_name"), []) if c["id"] != client["id"]]
        if siblings and rng.random() < self._row_prob("ROW-CLIENT-MISMATCH"):
            form = self.v.pick("client", rng.choice(siblings), crange)
            return form.text, [(form.text, "HR_REVIEW:UNDECIDABLE", list(form.rules) + ["ROW-CLIENT-MISMATCH"])]
        form = self.v.pick("client", client, crange)
        return form.text, [(form.text, form.gold, list(form.rules))]

    def role_cell(self) -> tuple[str, list]:
        """역할 칸: 표기 변형 + 칸 단위 규칙(조합·상세·서술문·직책만·목록 밖 역할)."""
        rng, idx = self.rng, self.idx
        prob = {r["id"]: r["prob"] for r in self.rules["role"]}
        if rng.random() < prob["RL-RANK-ONLY"]:
            text = rng.choice(["팀장", "수석", "그룹장"])
            return text, [(text, "EXCLUDED", ["RL-RANK-ONLY"])]
        if rng.random() < prob["RL-UNKNOWN"]:
            text = rng.choice(["SQL튜너", "성능 컨설턴트", "데이터 라벨러"])
            return text, [(text, "HR_REVIEW:NEW", ["RL-UNKNOWN"])]
        n = rng.randint(2, 3) if rng.random() < prob["RL-COMBO"] else 1
        roles = rng.choices(idx["roles"], idx["role_weights"], k=n * 2)
        roles = list({r["id"]: r for r in roles}.values())[:n]
        forms = [self.v.pick("role", r, (1, 6)) for r in roles]
        combo = ["RL-COMBO"] if len(forms) > 1 else []
        golds = [(f.text, f.gold, list(f.rules) + combo) for f in forms]
        if rng.random() < prob["RL-DESCRIPTION"]:
            y = rng.randint(2010, 2020)
            joined = rng.choice([", ", " / "]).join(f.text for f in forms)
            text = f"{y}~{y + rng.randint(1, 6)} {rng.choice(['SKT TANGO', 'ERP', 'NMS'])} 유지보수 사업 수행 / {joined} / 매년 {rng.randint(3, 40)}억 이상 규모"
            return text, [(g[0], g[1], g[2] + ["RL-DESCRIPTION"]) for g in golds]
        if rng.random() < prob["RL-DETAIL"]:
            # `;` 뒤 상세는 같은 줄의 역할 모두에 붙는다 → 한 줄로 잇고, 원문도 `역할; 상세`로 기록
            detail = rng.choice(["인프라", "개발", "운영", "품질", "DB", "사업관리"])
            text = f"{rng.choice([', ', ' / ']).join(f.text for f in forms)}; {detail}"
            return text, [(f"{g[0]}; {detail}", g[1], g[2] + ["RL-DETAIL"]) for g in golds]
        return rng.choice([", ", " / ", "<br>"]).join(f.text for f in forms), golds

    def skill_cell(self, project: dict) -> tuple[str, list]:
        rng, cell = self.rng, self.rules["skill_cell"]
        ids = project["skill_ids"]
        count = min(len(ids), _clamp(rng.triangular(cell["count"]["min"], cell["count"]["max"], cell["count"]["median"]),
                                     cell["count"]["min"], cell["count"]["max"]))
        skills = [self.idx["skill"][s] for s in rng.sample(ids, count)]
        items = []
        for s in skills:
            f = self.v.pick("skill", s, (self.forms["skill"]["min"], self.forms["skill"]["max"]))
            items.append((f.text, f.gold, list(f.rules)))
        if items and rng.random() < cell["duplicate"]:
            items.append(rng.choice(items))
        noise = cell["noise"]
        if rng.random() < noise["work_description"]["prob"]:
            t = rng.choice(["사업제안", "컨설팅", "인프라 구축", "SW 납품", "사업지원"])
            items.insert(rng.randint(0, len(items)), (t, "EXCLUDED", ["SKILL-NOISE-WORK"]))
        if rng.random() < noise["role_name"]["prob"]:
            t = rng.choice(["PM", "사업관리"])
            items.insert(rng.randint(0, len(items)), (t, "EXCLUDED", ["SKILL-NOISE-ROLE"]))
        if rng.random() < noise["internal_system"]["prob"]:
            owner = self.v.final_client.get(project["id"])
            systems = [s for s in self.idx["internal_systems"] if s["owner_client_id"] == owner] or self.idx["internal_systems"]
            s = rng.choice(systems)
            items.append((s["name"], s["id"], ["SKILL-NOISE-SYSTEM"]))
        seps, weights = zip(*cell["separators"].items())
        text = ""
        for i, (t, _, _) in enumerate(items):
            text += (rng.choices(seps, weights)[0] if i else "") + t
        return text, items

    def date_cells(self, part: Participation) -> tuple[str, str]:
        fmt = self.rules["dates"]["formats"]
        if self.rng.random() < fmt["N년 M개월"]:
            end = part.end or BASE_DATE
            months = (end.year - part.start.year) * 12 + end.month - part.start.month + 1
            return ym_text(months), ""
        return part.start.strftime("%Y%m%d"), part.end.strftime("%Y%m%d") if part.end else self.rules["dates"]["ongoing"]

    # 섹션 ----------------------------------------------------------------
    def write(self, person: Person, shared_ids: set[str]) -> tuple[str, list[dict]]:
        rng, std, idx = self.rng, self.std, self.idx
        self.lines, self.trace, self.file_id = [], [], person.pid

        first = min(p.start for p in person.rows)
        hired = date(first.year, first.month, 1) - timedelta(days=30 * rng.randint(0, 36))
        tenure_m = (BASE_DATE.year - hired.year) * 12 + BASE_DATE.month - hired.month
        extra_m = 0 if rng.random() < 0.5 else rng.randint(6, 96)
        total_m = tenure_m + extra_m

        jobs = self._jobs(total_m, hired)
        self.add(f"# 구성원 {person.pid}", "## 프로필", "", "### 경력 및 직무 전문성 요약", "")
        self.add(*table(["전체 경력", "근속연수"], [[f"{total_m / 12:.1f}년", f"{tenure_m / 12:.1f}년"]]), "")
        self.add(*table(["직무", "직무등급", "스킬셋", "스킬셋 수준", "직무별 경력", "스킬셋 부여일", "직무 표준 정의", "스킬셋 표준 역할 범위"],
                        [[j["job"]["name"], j["grade"], j["skillset"]["name"], f"Lv.{j['level']}", j["career"],
                          j["granted"], j["job"]["definition"], j["skillset"]["scope"]] for j in jobs]), "")

        self.add("## 경력 및 이력", "", "### 주요 경력", "", "**입사 후 전체 발령/이동 이력**", "")
        self.add(*table(["팀 이름", "시작일", "종료일", "수행업무 및 조직 맥락"], self._assignments(hired)), "")

        self.add("## 프로젝트 수행이력", "", "_본인이 기술한 프로젝트별 수행역할·주요성과·활용기술 (역량 근거)._", "")
        self._projects(person, shared_ids)

        self.add("## 보유역량 및 기술", "", "### 핵심역량", "")
        self.add(*[f"- {c['sentence']}" for c in rng.sample(std["core_competency"], 3)], "")
        self.add("### 직무 및 스킬셋", "")
        self.add(*table(["직무", "직무등급", "스킬셋", "스킬셋레벨", "경력", "설명", "레벨사유"],
                        [[j["job"]["name"], j["grade"], j["skillset"]["name"], f"Lv.{j['level']}", j["career"],
                          rng.choice(j["skillset"]["descriptions"]),
                          rng.choice(idx["level_reason"].get(j["skillset"]["id"], ["-"]))] for j in jobs]), "")
        self.add("### 보유기술", "")
        self._member_skills(jobs)

        self.add("## 자격 및 전문활동", "", "### 자격증", "")
        self._certifications(hired)
        self.add("### 전문가활동", "")
        self._activities(hired)
        self.add("### 포상", "")
        self._awards(hired)
        return "\n".join(self.lines).rstrip() + "\n", self.trace

    def _jobs(self, total_m: int, hired: date) -> list[dict]:
        rng, idx = self.rng, self.idx
        n = _clamp(rng.triangular(1, 9, 3), 1, 9)
        out = []
        for ss in rng.sample(self.std["skillset"], n):
            out.append({"skillset": ss, "job": idx["job"][ss["job_id"]],
                        "grade": rng.choice(self.std["job_grade"])["name"], "level": rng.randint(1, 5),
                        "career": ym_text(rng.randint(12, max(12, total_m)) // 12 * 12),
                        "granted": rand_date(rng, max(hired, date(2015, 1, 1)), BASE_DATE).isoformat()})
        return out

    def _assignments(self, hired: date) -> list[list]:
        """발령 이력: 입사일~기준일을 n개 구간으로 나누고, 그 연도에 있던 팀을 고른다. 최신순."""
        rng = self.rng
        days = (BASE_DATE - hired).days
        n = min(_clamp(rng.triangular(5, 48, 30), 5, 48), max(1, days // 30))
        cuts = sorted(rng.sample(range(1, days), n - 1)) if n > 1 else []
        starts = [hired] + [hired + timedelta(days=c) for c in cuts]
        rows = []
        for i, s in enumerate(starts):
            end = starts[i + 1] - timedelta(days=1) if i + 1 < len(starts) else None
            teams = [t for t in self.std["team"] if t["from_year"] <= s.year <= (t["to_year"] or BASE_DATE.year)]
            team = rng.choice(teams or self.std["team"])
            rows.append([team["name"], s.isoformat(), end.isoformat() if end else "현재", ""])
        return rows[::-1]

    def _projects(self, person: Person, shared_ids: set[str]) -> None:
        rng = self.rng
        grouped = collections.defaultdict(list)
        for part in sorted(person.rows, key=lambda p: p.start, reverse=True):
            title = next(t for t, y in PERIOD_GROUPS if part.start.year >= y)
            grouped[title].append(part)
        header = ["프로젝트", "도메인", "고객사", "수행역할", "주요성과", "고객커버범위", "보유기술", "시작일", "종료일"]
        for title, _ in PERIOD_GROUPS:
            self.add(f"### {title}", "")
            if not grouped[title]:
                self.add("_(데이터 없음)_", "")
                continue
            self.add(row(header), "| " + " | ".join("---" for _ in header) + " |")
            for part in grouped[title]:
                project = part.project
                cells, golds = {}, {}
                for column, build in (("project", lambda: self.project_cell(part, project["id"] in shared_ids)),
                                      ("domain", lambda: (self.idx["domain"][project["domain_id"]], [])),
                                      ("client", lambda: self.client_cell(project)),
                                      ("role", self.role_cell),
                                      ("skills", lambda: self.skill_cell(project))):
                    b = self.blank(column)
                    cells[column], golds[column] = (b, []) if b is not None else build()
                start, end = self.date_cells(part)
                line = len(self.lines) + 1
                self.add(row([cells["project"], cells["domain"], cells["client"], cells["role"],
                              project["achievement"], "-", cells["skills"], start, end]))
                for column in ("project", "client", "role", "skills"):
                    for i, (raw, gold, rules) in enumerate(golds[column]):
                        self.gold(column, line, raw, gold, rules, i)
                self.stats["프로젝트 행"] += 1
            self.add("")

    def _member_skills(self, jobs: list[dict]) -> None:
        rng = self.rng
        if rng.random() < 0.10:
            self.add("_(데이터 없음)_", "")
            return
        n = _clamp(rng.lognormvariate(math.log(15), 0.9), 1, 92)
        names = {j["skillset"]["name"] for j in jobs}
        cats = self.std["tech_category"]
        weights = [3 if names & set(c["skillsets"]) else 1 for c in cats]
        rows, seen = [], set()
        for _ in range(n * 3):
            if len(rows) >= n:
                break
            cat = rng.choices(cats, weights)[0]
            skill = rng.choice(cat["skills"])
            if (cat["category"], skill) not in seen:
                seen.add((cat["category"], skill))
                rows.append([cat["category"], skill, rng.choice(self.std["proficiency"])["name"]])
        self.add(*table(["분류", "기술", "숙련도"], rows), "")

    def _certifications(self, hired: date) -> None:
        rng, idx = self.rng, self.idx
        if rng.random() < 0.20:
            self.add("_(데이터 없음)_", "")
            return
        n = _clamp(rng.lognormvariate(math.log(2), 0.8), 1, 14)
        certs = rng.sample(self.std["certification"], n)
        if rng.random() < 0.1:
            certs.append(rng.choice(certs))                 # 같은 자격을 다시 딴 행 (같은 ID)
        self.add(row(["자격명", "구분", "발급기관", "취득일"]), "| --- | --- | --- | --- |")
        for cert in certs:
            name = self.v.pick("certification", cert, (self.forms["certification"]["min"], self.forms["certification"]["max"]))
            issuer = self.v.pick("cert_issuer", idx["cert_issuer"][cert["issuer_id"]],
                                 (self.forms["cert_issuer"]["min"], self.forms["cert_issuer"]["max"]))
            line = len(self.lines) + 1
            self.add(row([name.text, idx["cert_type"][cert["cert_type_id"]], issuer.text,
                          rand_date(rng, hired - timedelta(days=365 * 3), BASE_DATE).isoformat()]))
            self.gold("cert_name", line, name.text, name.gold, name.rules)
            self.gold("cert_issuer", line, issuer.text, issuer.gold, issuer.rules)
        self.add("")

    def _activities(self, hired: date) -> None:
        rng, idx = self.rng, self.idx
        if rng.random() < 0.70:
            self.add("_(데이터 없음)_", "")
            return
        for act in rng.sample(self.std["expert_activity"], rng.randint(1, 4)):
            start = rand_date(rng, hired, BASE_DATE)
            end = min(BASE_DATE, start + timedelta(days=rng.choice([0, 0, 1, 2, 30, 60])))
            self.add(f"**{act['title']}** _({idx['expert_scope'][act['scope_id']]} 전문가 활동 · "
                     f"{idx['expert_type'][act['activity_type_id']]} · {start.isoformat()}~{end.isoformat()})_")
            if act.get("description"):
                self.add(f"- {act['description']}")
            self.add("")

    def _awards(self, hired: date) -> None:
        rng = self.rng
        for award in rng.sample(self.std["award"], rng.randint(1, 4)):
            when = rand_date(rng, hired, BASE_DATE)
            self.add(f"- {award['title']} ({when.isoformat()} / {rng.choice(award['awarded_by'])})",
                     f"  - {rng.choice(award['reasons'])}")


# ---------------------------------------------------------------------------
# 실행
# ---------------------------------------------------------------------------

def build_index(std: dict) -> dict:
    idx = {
        "client": {c["id"]: c for c in std["client"]},
        "skill": {s["id"]: s for s in std["skill"]},
        "domain": {d["id"]: d["name"] for d in std["domain"]},
        "job": {j["id"]: j for j in std["job"]},
        "cert_type": {c["id"]: c["name"] for c in std["cert_type"]},
        "cert_issuer": {c["id"]: c for c in std["cert_issuer"]},
        "expert_scope": {s["id"]: s["name"] for s in std["expert_scope"]},
        "expert_type": {s["id"]: s["name"] for s in std["expert_activity_type"]},
        "project_client": collections.defaultdict(list),
        "level_reason": collections.defaultdict(list),
        "group": collections.defaultdict(list),
        "roles": std["role"],
        "internal_systems": [s for s in std["skill"] if s["owner_client_id"]],
    }
    for pc in std["project_client"]:
        idx["project_client"][pc["project_id"]].append((pc["client_id"], pc["relationship_kind"]))
    for lr in std["level_reason"]:
        idx["level_reason"][lr["skillset_id"]].append(lr["text"])
    for c in std["client"]:
        if c.get("group_name"):
            idx["group"][c["group_name"]].append(c)
    # 샘플 상위 역할: PM·PL·TA·AA
    top = {"R01": 0.20, "R02": 0.18, "R07": 0.10, "R06": 0.10}
    other = (1 - sum(top.values())) / (len(std["role"]) - len(top))
    idx["role_weights"] = [top.get(r["id"], other) for r in std["role"]]
    return idx


def summarize(people: list[Person], shared: set[str], solo: set[str], top_clients: set[str],
              trace: list[dict], stats: collections.Counter) -> None:
    counts = sorted(len(p.rows) for p in people)
    p90 = counts[int(len(counts) * 0.9) - 1] if counts else 0
    # 고객사 칸이 있는 행 중 상위 15곳이 들어간 행 (한 행에 고객사가 2개여도 1행으로 센다)
    client_rows = collections.defaultdict(set)
    for t in trace:
        if t["field"] == "client":
            client_rows[(t["file_id"], t["line"])].add(t["gold"])
    top_rows = sum(1 for golds in client_rows.values() if golds & top_clients)
    rows = stats["프로젝트 행"]
    print(f"구성원 {len(people)}명, 프로젝트 행 {rows}")
    print(f"  1인당 행: 중앙값 {statistics.median(counts)} / 상위 10% 경계 {p90} / 최대 {counts[-1]}")
    print(f"  프로젝트: 공동 {len(shared)} · 단독 {len(solo)} (공동 비율 {len(shared) / max(1, len(shared) + len(solo)):.1%})")
    print(f"  고객사 표기 중 상위 15곳: {top_rows / max(1, len(client_rows)):.1%}")
    for column in ("project", "client", "role", "skills", "domain"):
        print(f"  빈칸 {column}: {stats[f'빈칸:{column}'] / max(1, rows):.1%} (자리표시 {stats[f'자리표시:{column}']})")
    uniq = collections.defaultdict(set)
    for t in trace:
        uniq[t["field"]].add(t["raw"])
    print("  고유 표기: " + ", ".join(f"{k} {len(v)}" for k, v in sorted(uniq.items())))
    by_rule = collections.Counter(r for t in trace for r in t["rules"])
    print("  규칙 적용 상위: " + ", ".join(f"{k} {v}" for k, v in by_rule.most_common(12)))


def build_gold(out_dir: str, file_ids: list[str], trace: list[dict], path: str, known: set | None = None) -> None:
    """생성 기록을 전처리 mention에 맞춘다. 같은 칸에서 비교용 키가 같은 조각끼리 잇는다
    (전처리의 중복 제거·같은 역할 합치기로 생성 조각 여러 개가 mention 하나가 될 수 있다).
    known: 기준 정답지의 (field, 비교용 키) 집합. 주면 레코드마다 처음 보는 표기인지(unseen)를 붙인다."""
    by_cell = collections.defaultdict(list)
    for t in trace:
        by_cell[(t["file_id"], t["line"], t["field"])].append(t)
    records, used, problems = [], set(), collections.Counter()
    for file_id in file_ids:
        result = preprocess_profile(parse_profile(os.path.join(out_dir, f"{file_id}.md")))
        for m in result["mentions"]:
            fid, line = m["row_id"].rsplit(":", 1)
            key_of = MENTION_KEY.get(m["source_field"], lambda r: base_item(r)["key"])
            keys = {m["key"]} | {key_of(r) for r in m["attrs"].get("merged_raws", [])}
            hits = [t for t in by_cell[(fid, int(line), m["source_field"])] if key_of(t["raw"]) in keys]
            used.update(id(t) for t in hits)
            golds = list(dict.fromkeys(t["gold"] for t in hits))
            if not golds:
                problems["정답 없는 mention"] += 1
            elif len(golds) > 1:
                problems["정답이 둘 이상인 mention"] += 1
            levels = [t["level"] for t in hits if t["level"]]
            records.append({"mention_id": m["mention_id"], "file_id": fid, "line": int(line),
                            "field": m["source_field"], "raw": m["raw"],
                            "gold": golds[0] if len(golds) == 1 else (golds or None),
                            "rules": list(dict.fromkeys(r for t in hits for r in t["rules"])),
                            "level": max(levels, key=LEVEL_RANK.get) if levels else None})
    unmatched = [t for t in trace if id(t) not in used]
    for t in unmatched:
        records.append({"mention_id": None, "file_id": t["file_id"], "line": t["line"], "field": t["field"],
                        "raw": t["raw"], "gold": t["gold"], "rules": t["rules"], "level": t["level"]})
    if known is not None:
        for r in records:
            r["unseen"] = (r["field"], make_key(r["raw"])) not in known
        n = sum(r["unseen"] for r in records)
        print(f"처음 보는 표기 (기준 정답지에 없음): {n}/{len(records)}건")
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(f"정답지 {len(records)}건: mention {len(records) - len(unmatched)}, mention 없음 {len(unmatched)} "
          f"({dict(collections.Counter(r for t in unmatched for r in t['rules'] if r.startswith(('RL-', 'ROW-'))))})")
    for k, v in problems.items():
        print(f"  확인 필요 · {k}: {v}")


def main() -> None:
    ap = argparse.ArgumentParser(description="가상 프로필 생성")
    ap.add_argument("--count", type=int, default=200, help="구성원 수")
    ap.add_argument("--out", default=os.path.join(ROOT, "data", "generated"))
    ap.add_argument("--gold", default=os.path.join(ROOT, "data", "gold", "gold_normalize.jsonl"))
    ap.add_argument("--seed", type=int, help="난수 seed (기본: variant_rules.yml의 meta.seed)")
    ap.add_argument("--prefix", default="V", help="파일 ID 접두어 (시험용 T → T001.md)")
    ap.add_argument("--seeds", nargs="+", default=[os.path.join(ROOT, "generator", "variant_seeds.yml")],
                    help="별칭 파일들 (합쳐서 검증). 시험용은 개발용 + 비공개 시험용")
    ap.add_argument("--known-gold", help="이 정답지에 없던 표기를 unseen: true로 표시 (시험용: 개발용 정답지)")
    args = ap.parse_args()

    std = load_yaml("config", "standard.yml")
    rules = load_yaml("generator", "variant_rules.yml")
    seeds = {"schema_version": 1, "aliases": []}
    for path in args.seeds:
        with open(path, encoding="utf-8") as f:
            part = yaml.safe_load(f)
        if part.get("schema_version") != 1:
            raise SystemExit(f"{path}: schema_version이 1이 아님")
        seeds["aliases"] += part.get("aliases") or []
    validate_seeds(seeds, std, rules)
    for sec in ("client", "project", "skill", "role", "certification", "cert_issuer", "row"):
        for r in rules[sec]:
            if r.get("level"):
                RULE_LEVEL[r["id"]] = r["level"]

    rng = Random(rules["meta"]["seed"] if args.seed is None else args.seed)
    idx = build_index(std)
    variants = Variants(rng, std, rules, seeds)

    # 0. 상위 15곳: 고객사 행의 60%. C80(SK AX)은 사내 프로젝트에만 나오므로 뺀다
    top_clients = set(rng.sample(sorted(c["id"] for c in std["client"] if c["id"] != "C80"), 15))
    seeded_projects = {a["standard_id"] for a in seeds["aliases"] if a["entity_type"] == "project"}

    width = max(3, len(str(args.count)))
    people = [Person(f"{args.prefix}{i:0{width}d}", _clamp(rng.lognormvariate(math.log(13), 0.857), 3, 200))
              for i in range(1, args.count + 1)]
    shared, solo = assign_projects(rng, std, people, top_clients, seeded_projects, variants.final_client)

    os.makedirs(args.out, exist_ok=True)
    stats: collections.Counter = collections.Counter()
    writer = Writer(rng, std, rules, variants, idx, stats)
    trace_all = []
    for person in people:
        text, trace = writer.write(person, shared)
        with open(os.path.join(args.out, f"{person.pid}.md"), "w", encoding="utf-8") as f:
            f.write(text)
        trace_all.extend(trace)

    summarize(people, shared, solo, top_clients, trace_all, stats)
    known = None
    if args.known_gold:
        with open(args.known_gold, encoding="utf-8") as f:
            known = {(g["field"], make_key(g["raw"])) for g in map(json.loads, f)}
    build_gold(args.out, [p.pid for p in people], trace_all, args.gold, known)
    print(f"→ {args.out}, {args.gold}")


if __name__ == "__main__":
    main()
