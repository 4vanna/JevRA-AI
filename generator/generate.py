"""가상 프로필 생성: standard.yml + variant_rules.yml + variant_seeds.yml (+ LLM) → V001.md ~

재생성 (저장소 루트에서, LLM 키는 .env의 GENERATOR_LLM_API_KEY):
    python generator/generate.py --count 500 --llm-typo --out data/generated --gold data/gold/gold_normalize.jsonl

시험용 (다른 seed·ID 접두어 T·LLM 오타 추가, 개발용 정답지에 없던 표기는 unseen: true):
    python generator/generate.py --count 100 --seed 20261117 --prefix T --llm-typo \
        --out data/test/profiles --gold data/test/gold_test.jsonl --known-gold data/gold/gold_normalize.jsonl

- 난수는 variant_rules.yml의 meta.seed로 고정한다 (--seed로 바꿈). 입력 파일과 --count가 같으면 결과도 같다.
- 정답지는 생성한 프로필을 src/preprocess로 다시 처리해 mention_id마다 정답 ID·적용 규칙·난이도를 붙인다.
  전처리가 mention으로 만들지 않는 조각(직책만 있는 칸)은 mention_id 없이 남긴다.
- 생성 기준은 데이터 정리(v 3.0)와 generator/생성기준.md를 따른다.
  「LLM으로 변형 생성하기」 칸 = 변형 규칙 코드 + seed (정답을 정확히 남기려고 LLM에 맡기지 않는다)
  「LLM으로 전부 생성하기」 칸 = LLM (구성원 1명당 1회 호출, 키가 없으면 fallback 문장)
"""
from __future__ import annotations

import argparse
import calendar
import collections
import concurrent.futures
import dataclasses
import hashlib
import json
import math
import os
import re
import statistics
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import date, timedelta
from random import Random

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src", "preprocess"))
from parser import parse_profile  # noqa: E402
from preprocess import (_standard, base_item, make_key, preprocess_client, preprocess_domains,  # noqa: E402
                        preprocess_profile, preprocess_project, preprocess_skill, preprocess_skills)

# 정답지를 mention에 맞출 때 쓰는 칸별 비교 키: 전처리가 mention key를 만드는 함수와 같게
# (기술은 버전을, 고객사·발급기관은 법인 표기를, 프로젝트는 사업 코드를 키에서 뺀다)
MENTION_KEY = {"project": lambda r: preprocess_project(r)["key"], "skills": lambda r: preprocess_skill(r)["key"],
               "client": lambda r: preprocess_client(r)["key"]}

BASE_DATE = date(2026, 10, 31)          # 기준일: 기준 연도 2026년, 진행 중인 이력의 끝
BASE_MONTH = BASE_DATE.strftime("%Y-%m")
LEVEL_RANK = {"easy": 1, "medium": 2, "hard": 3}
SEED_RULE = "SEED"

# 같은 값에서 다른 규칙보다 먼저 적용해야 하는 규칙 (표기 전체를 바꾸는 것)
REPLACE_FIRST = {"CL-ABBR", "CL-LANG", "SK-SHORT", "SK-LANG", "SK-TRUNC", "RL-ENGLISH", "RL-FREE",
                 "CT-ABBR", "CT-LANG", "CT-PAREN", "PJ-YEARLY-OPS", "JB-LANG", "JB-ABBR", "GR-LANG",
                 "SS-LANG", "SS-ABBR", "TM-LANG", "TM-ABBR", "DM-LANG", "MK-LANG", "MK-PAREN"}
# 전처리가 칸 안 값을 나누는 구분자 (src/preprocess/preprocess.py와 같게)
CELL_SEPARATORS = {"skill": r"[,;·/]|\s&\s", "client": r"\s/\s", "role": r"[,/;]", "domain": r"\s/\s"}
SPLITTERS = {"skill": preprocess_skills, "domain": preprocess_domains}
# 표기 변형 규칙이 있는 standard 섹션 (데이터 정리 v3.0 「LLM으로 변형 생성하기」 칸)
VARIANT_SECTIONS = ("client", "project", "skill", "role", "certification", "job", "job_grade", "skillset",
                    "team", "domain", "member_skill")
# 역할 칸 전체에 적용하는 규칙. 표기 변형 단계에서는 뽑지 않는다
ROLE_CELL_RULES = {"RL-COMBO", "RL-DETAIL", "RL-DESCRIPTION", "RL-VERBOSE", "RL-RANK-ONLY", "RL-UNKNOWN"}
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
    rule_ids = {r["id"] for sec in VARIANT_SECTIONS for r in rules[sec]}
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


# 자격명 --------------------------------------------------------------------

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


# 직무 · 직무등급 · 스킬셋 · 팀 · 도메인 · 보유기술 (닫힌 값의 표기만 바꾼다) -------------------

def _swap_word(rng, text, pairs) -> str | None:
    """단어 하나를 짝 표기로 바꾼다 (양방향). 영문 단어 안쪽은 건드리지 않는다 (Infra ↛ Infrastructure 속)."""
    found = []
    for a, b in pairs:
        for x, y in ((a, b), (b, a)):
            pat = rf"(?<![A-Za-z]){re.escape(x)}(?![A-Za-z])"
            if re.search(pat, text):
                found.append((pat, y))
    if not found:
        return None
    pat, y = rng.choice(found)
    return re.sub(pat, lambda _: y, text, count=1)


def _seed_or(rule: str, fallback):
    """seed가 있으면 절반은 seed 표기, 아니면 코드 변형."""
    def apply(rng, text, ctx):
        options = ctx["seeds"].get(rule, [])
        if options and rng.random() < 0.5:
            return rng.choice(options)
        return fallback(rng, text, ctx)
    return apply


def _case(rng, text, ctx):
    if not re.search(r"[A-Za-z]{2,}", text):
        return None
    out = rng.choice([text.upper(), text.lower(), text.title()])
    return out if out != text else None


def _symbol(rng, text, ctx):
    """슬래시·하이픈·가운뎃점 바꾸기, 없으면 띄어쓰기 하나 빼기."""
    if "/" in text:
        return text.replace("/", rng.choice(["·", " / ", ", "]), 1)
    if "-" in text:
        return text.replace("-", rng.choice(["", " "]), 1)
    return _space(rng, text, ctx)


def _space(rng, text, ctx):
    """띄어쓰기 하나 빼기, 없으면 한글·영문·숫자 경계에 하나 넣기."""
    spaces = [m.start() for m in re.finditer(" ", text)]
    if spaces:
        i = rng.choice(spaces)
        return text[:i] + text[i + 1:]
    cuts = [m.start() for m in re.finditer(r"(?<=[A-Za-z0-9.])(?=[가-힣])|(?<=[가-힣])(?=[A-Za-z0-9])", text)]
    if not cuts:
        return None
    i = rng.choice(cuts)
    return text[:i] + " " + text[i:]


WORD_ABBR = [("Management", "Mgmt."), ("Development", "Dev."), ("Software", "SW"), ("Engineering", "Eng."),
             ("Business", "Biz."), ("Generative AI", "GenAI"), ("Technology", "Tech."), ("Infrastructure", "Infra")]

jb_abbr = _seed_or("JB-ABBR", lambda rng, text, ctx: _swap_word(rng, text, WORD_ABBR))


def gr_suffix(rng, text, ctx):
    return rng.choice([f"{text}급", f"{text} 등급", f"{text} Level"])


GRADE_SHORT = {"Associate": "Assoc.", "Specialist": "Spec.", "Expert": "Exp."}


def gr_case(rng, text, ctx):
    if text in GRADE_SHORT and rng.random() < 0.4:
        return GRADE_SHORT[text]
    return _case(rng, text, ctx)


ss_abbr = _seed_or("SS-ABBR", lambda rng, text, ctx: _swap_word(rng, text, WORD_ABBR))


def ss_suffix(rng, text, ctx):
    return rng.choice([f"{text} 도메인", f"{text} Domain Expert", f"{text} Domain"])


TEAM_UNIT = re.compile(r"\s*(팀|그룹|담당)$")


def tm_number(rng, text, ctx):
    m = re.search(r"(\d+)\s*(팀|그룹|담당)$", text)
    if not m:
        return None
    n, unit = m.groups()
    return text[:m.start()] + rng.choice([f"제{n}{unit}", f"{n}{unit}" if " " in m.group(0) else f"{n} {unit}"])


tm_abbr = _seed_or("TM-ABBR", lambda rng, text, ctx: _swap_word(rng, text, [("Biz.", "Business"), ("Tech.", "Technology"),
                                                                            ("Infra", "Infrastructure"), ("Solution", "Sol.")]))


def tm_case(rng, text, ctx):
    words = re.findall(r"[A-Za-z]{2,}", text)
    if not words:
        return None
    w = rng.choice(words)
    out = text.replace(w, w.lower() if w != w.lower() else w.upper(), 1)
    return out if out != text else None


def tm_unit_drop(rng, text, ctx):
    """조직 단위 빼기. 단위만 다른 팀(…팀 / …그룹 / …담당)이 있으면 판단 불가."""
    m = TEAM_UNIT.search(text)
    if not m or not text[:m.start()].strip():
        return None
    base = text[:m.start()].strip()
    if len(ctx["team_units"].get(make_key(base), ())) > 1:
        ctx["gold"] = "HR_REVIEW:UNDECIDABLE"
    return base


def dm_symbol(rng, text, ctx):
    return text.replace("/", rng.choice(["·", ", ", ","])) if "/" in text else None


def dm_paren(rng, text, ctx):
    words = text.split(" ")
    if len(words) < 2:
        return None
    if rng.random() < 0.5:
        return f"{words[0]}({words[1]})" + ("".join(" " + w for w in words[2:]))
    return "_".join(w.replace("-", "") for w in words)


def dm_space(rng, text, ctx):
    m = re.match(r"제(\d)(.+)$", text)
    if m and rng.random() < 0.6:
        return rng.choice([f"제{m.group(1)} {m.group(2)}", f"{m.group(1)}{m.group(2)}"])
    return _space(rng, text, ctx)


def mk_case(rng, text, ctx):
    if "-" in text and re.search(r"[A-Za-z]-[A-Za-z]", text) and rng.random() < 0.5:
        return text.replace("-", "", 1)
    return _case(rng, text, ctx)


def mk_space(rng, text, ctx):
    if re.search(r"\s+[,/]|[,/]\s+|\s{2,}", text):
        return re.sub(r"\s{2,}", " ", re.sub(r"\s*([,/])\s*", lambda m: m.group(1) + (" " if m.group(1) == "," else ""), text))
    if "/" in text:
        return text.replace("/", " / ", 1)
    return None


def mk_paren(rng, text, ctx):
    """약어(풀네임) 꼴만: Amazon Web Services(AWS) → AWS / SDN (Software-Defined Networking) → SDN.
    설명이 든 괄호(설계 (요구사항 정의, 기능 도출 등))는 다른 뜻이 될 수 있어 건드리지 않는다."""
    m = re.match(r"^([^(),]+?)\s*\(([^(),]+)\)$", text)
    if not m:
        return None
    outer, inner = m.groups()
    abbr = next((x for x in (outer, inner) if re.fullmatch(r"[A-Z][A-Z0-9]{1,5}", x)), None)
    if not abbr:
        return None
    full = inner if abbr == outer else outer
    return abbr if rng.random() < 0.7 else f"{full} ({abbr})" if abbr == inner else f"{full}({abbr})"


MK_TYPOS = {"Architectue": "Architecture", "Rsik": "Risk"}       # standard 보유기술 표기 속 오타


def mk_typo_fix(rng, text, ctx):
    for a, b in MK_TYPOS.items():
        if a in text:
            return text.replace(a, b)
    return None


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
    "JB-ABBR": jb_abbr, "JB-LANG": _seed("JB-LANG"), "JB-SYMBOL": _symbol, "JB-CASE": _case,
    "GR-LANG": _seed("GR-LANG"), "GR-SUFFIX": gr_suffix, "GR-CASE": gr_case,
    "SS-SYMBOL": _symbol, "SS-ABBR": ss_abbr, "SS-LANG": _seed("SS-LANG"), "SS-CASE": _case, "SS-SUFFIX": ss_suffix,
    "TM-SPACE": _space, "TM-LANG": _seed("TM-LANG"), "TM-NUMBER": tm_number, "TM-ABBR": tm_abbr,
    "TM-CASE": tm_case, "TM-UNIT-DROP": tm_unit_drop,
    "DM-SYMBOL": dm_symbol, "DM-PAREN": dm_paren, "DM-SPACE": dm_space, "DM-LANG": _seed("DM-LANG"),
    "MK-CASE": mk_case, "MK-SPACE": mk_space, "MK-LANG": _seed("MK-LANG"),
    "MK-PAREN": _seed_or("MK-PAREN", mk_paren), "MK-TYPO-FIX": mk_typo_fix,
}

# 조건부 규칙(when)의 조건
WHEN = {"PJ-YEARLY-OPS": lambda ctx: ctx["rec"]["business_type"] == "운영",
        "SS-SUFFIX": lambda ctx: ctx["rec"]["job_id"] == "J07",                       # Domain Expert 스킬셋
        "MK-TYPO-FIX": lambda ctx: any(t in ctx["rec"]["name"] for t in MK_TYPOS)}


class Variants:
    """표준값 하나에 쓸 표기 목록(1~N개)을 만들고, 행마다 그중 하나를 고른다."""

    def __init__(self, rng: Random, std: dict, rules: dict, seeds: dict, typos: dict | None = None):
        self.rng = rng
        self.typos = typos or {}                    # (etype, ID) → LLM 오타 표기 (--llm-typo일 때만)
        self.typo_prob = rules["llm_typo"]["prob"] if typos is not None else 0
        self.std = std
        self.rules = rules
        self.max_rules = rules["meta"]["max_rules_per_value"]
        self.seeds = collections.defaultdict(lambda: collections.defaultdict(list))   # (etype, sid) → rule → [alias]
        for a in seeds["aliases"]:
            self.seeds[(a["entity_type"], a["standard_id"])][a.get("rule") or SEED_RULE].append(nfc(a["alias"]))
        self.forms: dict[tuple, list[Form]] = {}
        self.names = {etype: {r["id"]: r["name"] for r in std[etype]} for etype in VARIANT_SECTIONS}
        # etype → 비교 키 → ID들. standard 안에서도 키가 같은 항목이 있다 (팀 4묶음, 보유기술 5쌍: 문맥으로 구분)
        self.taken: dict[str, dict[str, set]] = {etype: collections.defaultdict(set) for etype in VARIANT_SECTIONS}
        for etype in VARIANT_SECTIONS:
            for r in std[etype]:
                self.taken[etype][make_key(r["name"])].add(r["id"])
        self.clients = {c["id"]: c for c in std["client"]}
        self.final_client = {pc["project_id"]: pc["client_id"] for pc in std["project_client"]}   # v3.0: 최종 고객만
        self.project_keys = self._project_keys()
        self.team_units = collections.defaultdict(set)      # 단위 뺀 팀 이름 → 단위들 (TM-UNIT-DROP 판단 불가)
        for t in std["team"]:
            m = TEAM_UNIT.search(t["name"])
            if m:
                self.team_units[make_key(t["name"][:m.start()])].add(m.group(1))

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
               "project_keys": self.project_keys, "team_units": self.team_units, "client": None,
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
        """다른 ID의 표기와 겹치거나, 전처리가 칸을 쪼개는 구분자가 새로 생기면 버린다 (oraclepl/sql).
        standard 표기부터 다른 ID와 키가 같으면(공공사업 1팀 / 공공사업1팀) 그 키는 허용한다 (문맥으로 판정)."""
        key = make_key(form.text)
        sep = CELL_SEPARATORS.get(etype)
        if sep and re.search(sep, form.text) and not re.search(sep, self.names[etype][sid]):
            return False
        split = SPLITTERS.get(etype)       # 전처리가 표준명보다 더 잘게 쪼개면 버린다 (Oracle PL/SQL → oraclepl / sql)
        if split and len(split(form.text)) != len(split(self.names[etype][sid])):
            return False
        others = self.taken[etype].get(key, set()) - {sid}
        return bool(key) and (not others or key == make_key(self.names[etype][sid]))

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
        # LLM 오타: prob 확률로 표기 후보 하나를 오타로 바꾼다 (--llm-typo 아니면 난수도 쓰지 않아 기존 결과 그대로)
        if self.typo_prob and self.rng.random() < self.typo_prob and self.typos.get(key):
            typo = Form(self.typos[key], (LLM_TYPO,), rec["id"])
            if typo.text not in candidates and self._usable(etype, typo, rec["id"]):
                chosen[self.rng.randrange(len(chosen))] = typo
        for f in chosen:
            if f.gold == rec["id"]:
                self.taken[etype][make_key(f.text)].add(rec["id"])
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


# 연차 구간 (이름, 비율, 전체 경력 년 [하한, 상한)) — 신입~고연차를 고르게 (#170)
CAREER_BANDS = [("신입", 0.10, 0.1, 1), ("저연차", 0.20, 1, 4), ("중간", 0.30, 4, 10),
                ("시니어", 0.25, 10, 20), ("고연차", 0.15, 20, 30)]
SKILLSET_COUNT = {"신입": (1, 1), "저연차": (1, 2), "중간": (1, 3), "시니어": (2, 5), "고연차": (3, 9)}
# 등급 규칙 (#170): (경력 단계 + 관련 프로젝트 행 단계) / 2 내림 — 둘 다 높아야 높다. 값은 각 단계의 상한(미만).
GRADE_CUTS = ([3, 9, 15, 22, math.inf], [3, 8, 16, 26, math.inf])     # 직무등급 G1~G5: 전체 경력(년), 전체 프로젝트 행
LEVEL_CUTS = ([2, 5, 9, 15, math.inf], [2, 4, 8, 14, math.inf])      # 스킬셋 Lv1~5: 직무별 경력(년), 그 스킬셋 관련 행
PROFICIENCY_CUTS = ([3, 10, math.inf], [2, 4, math.inf])             # 숙련도 하·중·상: 전체 경력(년), 그 보유기술 관련 행
MAIN_ROLE_SHARE = 0.5        # 프로젝트 행 역할의 절반은 그 사람 주 역할(1~3개)에서, 절반은 샘플 비중에서 (같은 사람은 비슷한 일을 한다)


@dataclass
class Person:
    pid: str
    band: str                    # 연차 구간 이름
    hired: date                  # 입사일 (프로젝트는 이 뒤에만)
    tenure_m: int                # 근속 개월
    total_m: int                 # 전체 경력 개월 (= 근속 + 입사 전 경력)
    quota: int                   # 프로젝트 수 (근속에 비례)
    rows: list[Participation] = field(default_factory=list)

    @property
    def start_month(self) -> str:
        return self.hired.strftime("%Y-%m")


def make_person(rng: Random, pid: str, band: tuple) -> Person:
    """경력을 먼저 뽑고 입사일·프로젝트 수를 거기에 맞춘다 (#170: 경력이 길수록 프로젝트가 많다).
    입사 전 경력은 신입 0, 나머지 40%만 최대 8년(전체의 40% 이하)."""
    name, _, lo, hi = band
    total_m = _clamp(rng.uniform(lo, hi) * 12, max(1, int(lo * 12)), int(hi * 12) - 1)
    extra_m = 0 if name == "신입" or rng.random() < 0.6 else rng.randint(1, max(1, min(96, total_m * 4 // 10)))
    tenure_m = max(1, total_m - extra_m)
    y, m = divmod(BASE_DATE.year * 12 + BASE_DATE.month - 1 - tenure_m, 12)
    hired = date(y, m + 1, rng.randint(1, 28))
    quota = rng.randint(1, 2) if tenure_m < 12 else _clamp(tenure_m / 12 * rng.uniform(1.0, 1.5), 1, 60)
    return Person(pid, name, hired, tenure_m, tenure_m + extra_m, quota)


def part_months(start: date, end: date | None) -> int:
    """수행 개월 (시작 달·끝 달 포함, 진행 중은 기준일까지). 프로젝트 표의 `N년 M개월` 칸과 같은 셈"""
    end = end or BASE_DATE
    return (end.year - start.year) * 12 + end.month - start.month + 1


def _rank(years: float, rows: int, cuts: tuple[list, list]) -> int:
    """경력 단계와 관련 행 단계(각각 1부터)의 평균 내림 → 1부터의 등급"""
    step = lambda v, cs: next(i for i, c in enumerate(cs, 1) if v < c)
    return (step(years, cuts[0]) + step(rows, cuts[1])) // 2


def job_grade(years: float, rows: int) -> str:
    """직무등급 G1~G5: 전체 경력 + 전체 프로젝트 행 수"""
    return f"G{_rank(years, rows, GRADE_CUTS)}"


def skillset_level(years: float, rows: int) -> int:
    """스킬셋 수준 1~5: 직무별 경력 + 그 스킬셋 관련 프로젝트 행 수"""
    return _rank(years, rows, LEVEL_CUTS)


def proficiency(years: float, rows: int) -> str:
    """보유기술 숙련도: 전체 경력 + 그 보유기술 관련 프로젝트 행 수. 관련 행이 없으면 최대 중"""
    return "하중상"[_rank(years, rows, PROFICIENCY_CUTS) - 1]


def row_skillsets(r: dict, ev: dict) -> set[str]:
    """프로젝트 행 하나(보이는 역할·도메인 ID)가 근거가 되는 스킬셋 (config/evidence.yml)"""
    out = set().union(*(ev["role_skillset"].get(x, ()) for x in r["roles"]))
    if r["roles"] & set(ev["domain_roles"]):
        out |= {ev["domain_skillset"][d] for d in r["domains"] if d in ev["domain_skillset"]}
    return out


def related_rows(rows: list[dict], idx: dict) -> tuple[collections.Counter, collections.Counter]:
    """보이는 프로젝트 행 → (스킬셋별 관련 행 수, 보유기술별 관련 행 수).
    보유기술 관련 행 = 같은 이름 기술(S…)을 쓴 행 + 그 분류의 스킬셋 근거가 있는 행."""
    ss_rows, ms_rows = collections.Counter(), collections.Counter()
    for r in rows:
        ss = row_skillsets(r, idx["evidence"])
        ss_rows.update(ss)
        names = {idx["skillset_by_id"][s]["skillset"] for s in ss}
        ms = {m for s in r["skills"] for m in idx["s2ms"].get(s, ())}
        ms |= {m["id"] for c in idx["tech_category"] if names & set(c["skillsets"])
               for m in idx["member_skill"].get(c["category"], ())}
        ms_rows.update(ms)
    return ss_rows, ms_rows


def make_people(rng: Random, prefix: str, count: int) -> list[Person]:
    """연차 구간 비율대로 정확히 나눈 뒤 순서를 섞는다 (500명 = 50·100·150·125·75)."""
    cuts = [round(sum(b[1] for b in CAREER_BANDS[:i + 1]) * count) for i in range(len(CAREER_BANDS))]
    bands = [next(b for b, c in zip(CAREER_BANDS, cuts) if i < c) for i in range(count)]
    rng.shuffle(bands)
    width = max(3, len(str(count)))
    return [make_person(rng, f"{prefix}{i:0{width}d}", b) for i, b in enumerate(bands, 1)]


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


def _eligible(person: Person, project: dict) -> bool:
    """입사 뒤에도 계약이 이어진 프로젝트만 (입사 전 프로젝트는 배정하지 않음) · 같은 프로젝트 두 번 X"""
    return ((project["end_date"] or BASE_MONTH) >= person.start_month
            and all(r.project["id"] != project["id"] for r in person.rows))


def assign_projects(rng: Random, std: dict, people: list[Person], top_clients: set[str],
                    seeded_projects: set[str], final_client: dict, dates: dict) -> tuple[set[str], set[str]]:
    """공동 프로젝트(2~30명, 일부 50명 이상)를 먼저 채우고 남은 행은 단독 프로젝트로 채운다.
    공동:단독 프로젝트 수 비율은 약 24:76, 고객사 행의 60%는 상위 15곳에 배정한다.
    프로젝트는 그 사람의 입사 뒤에도 계약이 이어진 것만 배정한다 (#170)."""
    projects = [p for p in std["project"] if p["start_date"] <= BASE_MONTH]
    pools = {True: [], False: []}                 # 상위 15곳 프로젝트 / 나머지, 각각 무작위 순서
    for p in rng.sample(projects, len(projects)):
        pools[final_client.get(p["id"]) in top_clients].append(p)
    used: set[str] = set()
    rows = {True: 0, False: 0}
    total = sum(p.quota for p in people)

    def next_project(n_rows: int, ok) -> dict | None:
        """상위 15곳 행이 전체의 60%에 이를 때까지 상위 프로젝트를, 그 뒤로는 나머지를 고른다 (ok 를 만족하는 것만).
        상위 프로젝트는 476개뿐이라 참여자가 많은 공동 프로젝트에 먼저 쓴다."""
        want_top = rows[True] + n_rows <= 0.6 * total
        for top in (want_top, not want_top):
            pool = pools[top]
            for i, project in enumerate(pool):
                if project["id"] not in used and ok(project):
                    del pool[i]
                    used.add(project["id"])
                    return project
            reuse = [p for p in projects if (final_client.get(p["id"]) in top_clients) == top and ok(p)]
            if reuse:                             # 그쪽 프로젝트를 다 썼으면 다시 쓴다 (다른 쪽으로 넘어가면 60%가 깨짐)
                return rng.choice(reuse)
        return None

    def count(project: dict, n: int) -> None:
        rows[final_client.get(project["id"]) in top_clients] += n

    shared_ids: set[str] = set()
    pending = sorted(seeded_projects)             # seed가 있는 프로젝트는 공동으로 먼저 (표기 seed를 쓰게)
    shared_rows = 0
    while True:
        solo_est = total - shared_rows
        if len(shared_ids) >= 0.24 * (len(shared_ids) + solo_est) and not pending:
            break
        k = rng.randint(50, 60) if rng.random() < 0.03 else min(30, 2 + int(rng.expovariate(1 / 3)))
        open_people = [p for p in people if p.quota > len(p.rows)]
        if pending:
            pid = pending.pop(0)
            project = next(p for p in projects if p["id"] == pid)
            for pool in pools.values():
                if project in pool:
                    pool.remove(project)
            used.add(pid)
        else:
            if len(open_people) < 2:
                break
            project = next_project(k, lambda p: sum(_eligible(x, p) for x in open_people) >= 2)
            if project is None:
                break
        cand = [x for x in open_people if _eligible(x, project)]
        if len(cand) < 2:                         # seed 프로젝트가 오래됐으면 정원을 넘어서라도 경력이 맞는 사람으로
            cand = [x for x in people if _eligible(x, project)]
        members = _weighted_order(rng, cand, [max(1, x.quota - len(x.rows)) for x in cand])[:k]
        if len(members) < 2:
            continue
        _place_shared(rng, project, members, dates)
        count(project, len(members))
        shared_ids.add(project["id"])
        shared_rows += len(members)

    solo_ids: set[str] = set()
    for person in people:
        while len(person.rows) < person.quota:
            project = next_project(1, lambda p: _eligible(person, p))
            if project is None:
                break
            person.rows.append(_place(rng, project, None, dates, person.hired))
            count(project, 1)
            solo_ids.add(project["id"])
    return shared_ids, solo_ids - shared_ids


def _contract_months(project: dict) -> list[str]:
    """계약 기간의 달 목록. 종료가 비면(진행 중) 기준 달까지, 종료가 미래면 그 달까지 (종료일이 미래인 이력)."""
    return _months(project["start_date"], project["end_date"] or BASE_MONTH)


def _place(rng: Random, project: dict, anchor: str | None, dates: dict, hired: date) -> Participation:
    """개인 수행 기간 (정리: 프로젝트 기간에 종속, 확률적으로 늦게 시작·일찍 종료).
    기본은 계약 기간 중 입사 뒤 전체. 늦게 시작·일찍 종료는 dates.late_start·early_end의 prob·max_months.
    시작은 입사일 뒤·기준 달 전, 공동 프로젝트는 anchor 달을 모두 포함해 참여자끼리 기간이 겹친다."""
    months = _contract_months(project)
    last = len(months) - 1
    first = next(k for k, m in enumerate(months) if m >= hired.strftime("%Y-%m"))
    a = months.index(anchor) if anchor else None
    i, j = first, last
    if rng.random() < dates["late_start"]["prob"]:
        i = first + rng.randint(1, dates["late_start"]["max_months"])
    if rng.random() < dates["early_end"]["prob"]:
        j = last - rng.randint(1, dates["early_end"]["max_months"])
    now = max(k for k, m in enumerate(months) if m <= BASE_MONTH)
    i = min(i, now, a if a is not None else last)
    j = max(j, i, a if a is not None else 0)
    start = max(_day(rng, months[i]), hired)
    end = _day(rng, months[j], last=True)
    if end < start:
        end = start
    ongoing = project["end_date"] is None and j == last
    return Participation(project, start, None if ongoing else end)


def _place_shared(rng: Random, project: dict, members: list[Person], dates: dict) -> None:
    """참여자 모두의 입사 뒤인 달 중 가운데를 겹치는 달(anchor)로"""
    lo = max(x.start_month for x in members)
    months = [m for m in _contract_months(project) if lo <= m <= BASE_MONTH]
    anchor = months[len(months) // 2]
    for person in members:
        person.rows.append(_place(rng, project, anchor, dates, person.hired))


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
    """구성원 한 명의 Markdown과 정답 기록(trace), LLM으로 채울 칸(slots)을 만든다.
    LLM 칸은 자리표(⟦s3:text⟧)로 써 두고 fill_slots가 나중에 바꾼다. 자리표 하나는 줄 하나 안에만 있어 줄 번호가 안 바뀐다."""

    def __init__(self, rng: Random, std: dict, rules: dict, variants: Variants, idx: dict, stats: collections.Counter):
        self.rng, self.std, self.rules, self.v, self.idx, self.stats = rng, std, rules, variants, idx, stats
        self.forms = rules["forms"]
        blanks = rules["blanks"]
        self.blank_prob = {"project": blanks["project"], "client": blanks["client"], "skills": blanks["skill"],
                           "role": blanks["role"], "domain": 0.036}   # 도메인은 첨부 표 값 (YAML blanks에 없음)
        self.placeholders = list(blanks["placeholders"].items())
        self.lines: list[str] = []
        self.trace: list[dict] = []
        self.slots: list[dict] = []
        self.file_id = ""

    # 공통 ----------------------------------------------------------------
    def add(self, *lines: str) -> None:
        self.lines.extend(lines)

    def gold(self, field: str, line: int, raw: str, gold: str | list[str], rules=(), fragment: int = 0) -> None:
        levels = [RULE_LEVEL.get(r) for r in rules if RULE_LEVEL.get(r)]
        self.trace.append({"file_id": self.file_id, "line": line, "field": field, "fragment": fragment,
                           "raw": raw, "gold": gold, "rules": list(rules),
                           "level": max(levels, key=LEVEL_RANK.get) if levels else None})

    def pick(self, etype: str, rec: dict) -> Form:
        f = self.forms[etype]
        return self.v.pick(etype, rec, (f.get("min", 1), f.get("max", 6)))

    def gold_table(self, header: list[str], rows: list[tuple[list, list]]) -> None:
        """표 + 정답 기록. rows: (칸들, [(정답 칸 이름, 표기, Form)])"""
        self.add(row(header), "| " + " | ".join("---" for _ in header) + " |")
        for cells, golds in rows:
            line = len(self.lines) + 1
            self.add(row(cells))
            for field, form in golds:
                self.gold(field, line, form.text, form.gold, form.rules)
        self.add("")

    def slot(self, kind: str, context: dict, fallback: dict[str, str], check: dict | None = None) -> str:
        """LLM 전부 생성 칸 하나. fallback은 키가 없거나 답이 형식에 안 맞을 때 쓰는 값 (난수 순서를 키와 무관하게 유지)."""
        sid = f"s{len(self.slots)}"
        self.slots.append({"id": sid, "kind": kind, "context": context, "fallback": fallback, "check": check or {}})
        return sid

    @staticmethod
    def tok(sid: str, field: str = "text") -> str:
        return f"⟦{sid}:{field}⟧"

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
    def _visible_gold(self, part: Participation, cells: dict, golds: dict) -> None:
        """정답은 원문에 보이는 정보로만 정한다 (숨은 사실로 판단 불가를 만들지 않는다).
        - 연도·사업 유형·고객사를 뺀 프로젝트명: 같은 이름 후보 중 같은 행 고객사·수행 기간이 맞는 것이 하나면 그 프로젝트
        - 다른 계열사를 적은 고객사 칸(ROW-CLIENT-MISMATCH): 프로젝트명에 실제 고객사가 보일 때만 판단 불가
        - 이름 속 연도가 수행 기간과 2년 이상 차이: 판단 불가 (1년 차이는 허용)"""
        project = part.project
        written = {g for _, g, _ in golds["client"] if g in self.idx["client"]}
        p_end = (part.end or BASE_DATE).strftime("%Y-%m")
        for i, (raw, gold, rules) in enumerate(golds["project"]):
            if gold != "HR_REVIEW:UNDECIDABLE" or "ROW-YEAR-CONFLICT" in rules:
                continue
            same = set().union(*(ids for keys in self.v.project_keys.values() for ids in keys.values() if project["id"] in ids))
            fits = [q for q in same
                    if (not written or self.v.final_client.get(q) in written)
                    and q in self.idx["project"]
                    and self.idx["project"][q]["start_date"] <= p_end
                    and part.start.strftime("%Y-%m") <= (self.idx["project"][q]["end_date"] or "9999-12")]
            if fits == [project["id"]]:
                golds["project"][i] = (raw, project["id"], rules)
        for i, (raw, gold, rules) in enumerate(golds["project"]):     # 정책: 이름 속 연도가 수행 기간과 2년 이상 차이 → 판단 불가
            year = preprocess_project(raw)["year"]
            hi = (part.end or BASE_DATE).year
            if gold in self.idx["project"] and year and not part.start.year - 1 <= year <= hi + 1:
                golds["project"][i] = (raw, "HR_REVIEW:UNDECIDABLE", rules)
        shown = make_key(cells["project"] or "")
        final = self.idx["client"].get(self.v.final_client.get(project["id"]))
        for i, (raw, gold, rules) in enumerate(golds["client"]):
            if "ROW-CLIENT-MISMATCH" in rules and final and any(
                    make_key(n) and make_key(n) in shown for n in (final["name"], final.get("english_abbreviation"),
                                                                   re.sub(r"\s*주식회사\s*", "", final.get("legal_name") or ""))):
                golds["client"][i] = (raw, "HR_REVIEW:UNDECIDABLE", rules)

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
        """standard v3.0 project_client는 최종 고객만. 계약 주체 SK(C01)는 최종 고객이 SK그룹 계열사일 때 행 규칙으로 넣는다."""
        rng, idx = self.rng, self.idx
        crange = (self.forms["client"]["min"], self.forms["client"]["max"])
        if project["is_internal"]:
            form = self.v.pick("client", idx["client"]["C80"], crange)
            return form.text, [(form.text, "EXCLUDED", list(form.rules) + ["ROW-INTERNAL"])]
        client = idx["client"][self.v.final_client[project["id"]]]
        sk_affiliate = client.get("group_name") == "SK그룹" and client["id"] not in ("C01", "C80")
        if sk_affiliate and rng.random() < self._row_prob("ROW-CONTRACT"):
            form = self.v.pick("client", idx["client"]["C01"], crange)
            return form.text, [(form.text, form.gold, list(form.rules) + ["ROW-CONTRACT"])]     # 고객사 칸에 SK만 → SK가 고객사
        if sk_affiliate and rng.random() < self._row_prob("ROW-MULTI-CLIENT"):
            parts = [self.v.pick("client", c, crange) for c in (client, idx["client"]["C01"])]
            return " / ".join(p.text for p in parts), [(p.text, p.gold, list(p.rules) + ["ROW-MULTI-CLIENT"]) for p in parts]
        siblings = [c for c in idx["group"].get(client.get("group_name"), []) if c["id"] != client["id"]]
        if siblings and rng.random() < self._row_prob("ROW-CLIENT-MISMATCH"):
            form = self.v.pick("client", rng.choice(siblings), crange)
            return form.text, [(form.text, form.gold, list(form.rules) + ["ROW-CLIENT-MISMATCH"])]
        form = self.v.pick("client", client, crange)
        return form.text, [(form.text, form.gold, list(form.rules))]

    def domain_cell(self, project: dict) -> tuple[str, list]:
        form = self.pick("domain", self.idx["domain"][project["domain_id"]])
        return form.text, [(form.text, form.gold, list(form.rules))]

    def role_cell(self, project: dict) -> tuple[str, list]:
        """역할 칸: 표기 변형 + 칸 단위 규칙(조합·상세·서술문·풀어 쓴 문장·직책만·목록 밖 역할)."""
        rng, idx = self.rng, self.idx
        prob = {r["id"]: r["prob"] for r in self.rules["role"]}
        if rng.random() < prob["RL-RANK-ONLY"]:
            text = rng.choice(["팀장", "수석", "그룹장"])
            return text, [(text, "EXCLUDED", ["RL-RANK-ONLY"])]
        if rng.random() < prob["RL-UNKNOWN"]:
            text = rng.choice(["SQL튜너", "성능 컨설턴트", "데이터 라벨러"])
            return text, [(text, "HR_REVIEW:NEW", ["RL-UNKNOWN"])]
        n = rng.randint(2, 3) if rng.random() < prob["RL-COMBO"] else 1
        roles = rng.choices(idx["roles"], self.role_weights, k=n * 2)
        roles = list({r["id"]: r for r in roles}.values())[:n]
        forms = [self.v.pick("role", r, (1, 6)) for r in roles]
        if len(forms) == 1 and rng.random() < prob["RL-VERBOSE"]:
            # 정리: 사용자가 맡은 일을 문장으로 길게 풀어 씀 (LLM 전부 생성). 정답은 먼저 정한 역할 ID
            f = forms[0]
            fallback = rng.choice(VERBOSE_TEMPLATES).format(role=f.text)
            topic = re.sub(r"\s+", " ", re.sub(r"[\d'‘]+년?|\d+", "", project["name"])).strip()   # 숫자를 쓰지 않게 연도 뺀 이름
            sid = self.slot("role_verbose", {"role": f.text, "project": topic}, {"text": fallback},
                            check={"contains": f.text, "forbid": r"[,/;·&\d]|<br>|규모"})
            text = self.tok(sid)
            return text, [(text, f.gold, list(f.rules) + ["RL-VERBOSE"])]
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
            systems = noise["internal_system"]["systems"]           # 고객사 → 그 고객사 시스템 skill ID
            owner = self.v.final_client.get(project["id"])
            s = self.idx["skill"][rng.choice(systems.get(owner) or [i for ids_ in systems.values() for i in ids_])]
            items.append((s["name"], s["id"], ["SKILL-NOISE-SYSTEM"]))
        seps, weights = zip(*cell["separators"].items())
        text = ""
        for i, (t, _, _) in enumerate(items):
            text += (rng.choices(seps, weights)[0] if i else "") + t
        return text, items

    def date_cells(self, part: Participation) -> tuple[str, str]:
        fmt = self.rules["dates"]["formats"]
        if self.rng.random() < fmt["N년 M개월"]:
            return ym_text(part_months(part.start, part.end)), ""
        return part.start.strftime("%Y%m%d"), part.end.strftime("%Y%m%d") if part.end else self.rules["dates"]["ongoing"]

    # 섹션 ----------------------------------------------------------------
    def write(self, person: Person, shared_ids: set[str]) -> tuple[str, list[dict], list[dict]]:
        rng = self.rng
        self.lines, self.trace, self.slots, self.file_id = [], [], [], person.pid

        hired, tenure_m, total_m = person.hired, person.tenure_m, person.total_m   # make_person (#170)
        roles = self.idx["roles"]
        # 주 역할은 23개에서 고르게 (샘플 비중으로 뽑으면 주 직무가 PM 73%로 쏠림, #170)
        self.main = list(dict.fromkeys(r["id"] for r in rng.choices(roles, k=rng.randint(1, 3))))
        total = sum(self.idx["role_weights"])
        self.role_weights = [(1 - MAIN_ROLE_SHARE) * w / total + (MAIN_ROLE_SHARE / len(self.main) if r["id"] in self.main else 0)
                             for r, w in zip(roles, self.idx["role_weights"])]
        built = self._project_rows(person, shared_ids)       # 프로젝트 칸을 먼저 만들어 보이는 근거로 등급을 정한다 (#170)
        visible = [b["evidence"] for b in built]
        ss_rows, ms_rows = related_rows(visible, self.idx)

        jobs = self._jobs(person, ss_rows, len(visible))
        self.add(f"# 구성원 {person.pid}", "## 프로필", "", "### 경력 및 직무 전문성 요약", "")
        self.add(*table(["전체 경력", "근속연수"], [[f"{total_m / 12:.1f}년", f"{tenure_m / 12:.1f}년"]]), "")
        self.gold_table(["직무", "직무등급", "스킬셋", "스킬셋 수준", "직무별 경력", "스킬셋 부여일", "직무 표준 정의", "스킬셋 표준 역할 범위"],
                        [self._job_row(j, [f"Lv.{j['level']}", j["career"], j["granted"],
                                           j["job"]["job_definition"], j["skillset"]["skillset_scope"]]) for j in jobs])

        self.add("## 경력 및 이력", "", "### 주요 경력", "", "**입사 후 전체 발령/이동 이력**", "")
        self._assignments(hired, person)

        self.add("## 프로젝트 수행이력", "", "_본인이 기술한 프로젝트별 수행역할·주요성과·활용기술 (역량 근거)._", "")
        self._emit_projects(built)

        self.add("## 보유역량 및 기술", "", "### 핵심역량", "")
        summary = {"skillsets": [j["skillset"]["name"] for j in jobs]}
        sid = self.slot("competency", summary, {f"c{i}": s for i, s in
                                                enumerate(rng.sample(COMPETENCY_FALLBACK, 3), 1)})
        self.add(*[f"- {self.tok(sid, f'c{i}')}" for i in (1, 2, 3)], "")
        self.add("### 직무 및 스킬셋", "")
        rows = []
        for j in jobs:
            sid = self.slot("job_text", {"job": j["job"]["name"], "skillset": j["skillset"]["name"], "level": j["level"]},
                            {"description": f"• {j['skillset']['name']} 관련 업무 수행<br>• {j['job']['name']} 직무 역량 보유",
                             "level_reason": f"• Lv.{j['level']} 수준의 {j['skillset']['name']} 수행 경험"})
            rows.append(self._job_row(j, [f"Lv.{j['level']}", j["career"], self.tok(sid, "description"),
                                          self.tok(sid, "level_reason")]))
        self.gold_table(["직무", "직무등급", "스킬셋", "스킬셋레벨", "경력", "설명", "레벨사유"], rows)
        self.add("### 보유기술", "")
        self._member_skills(person, ms_rows, {r for b in built for r in b["evidence"]["skills"]})

        self.add("## 자격 및 전문활동", "", "### 자격증", "")
        self._certifications(hired)
        self.add("### 전문가활동", "")
        self._activities(hired)
        self.add("### 포상", "")
        self._awards(hired)
        return "\n".join(self.lines).rstrip() + "\n", self.trace, self.slots

    def _job_row(self, j: dict, rest: list) -> tuple[list, list]:
        """직무·직무등급·스킬셋 세 칸은 표마다 따로 표기를 고른다 (값은 같은 표준, 정리: 1-2와 같음)."""
        forms = [("job", self.pick("job", j["job"])), ("job_grade", self.pick("job_grade", j["grade"])),
                 ("skillset", self.pick("skillset", j["skillset"]))]
        return [f.text for _, f in forms] + rest, forms

    def _jobs(self, person: Person, ss_rows: collections.Counter, n_rows: int) -> list[dict]:
        """스킬셋 (#170): 보이는 프로젝트 행의 역할 근거(config/evidence.yml)가 많은 순으로 고른다. 개수는 연차 구간별,
        근거가 모자라면 주 역할의 스킬셋 → 무작위로 채움. 첫 스킬셋(주 직무)의 직무별 경력 = 전체 경력, 나머지는 그 10~70%.
        수준 = skillset_level(직무별 경력, 그 스킬셋 관련 행), 직무등급 = job_grade(전체 경력, 전체 행) — 사람마다 하나.
        부여일은 입사일·그 직무 시작·2015년 뒤."""
        rng, idx, total_m = self.rng, self.idx, person.total_m
        grade = idx["job_grade"][job_grade(total_m / 12, n_rows)]
        order = sorted(rng.sample(sorted(ss_rows), len(ss_rows)), key=lambda s: -ss_rows[s])
        order += [s for r in self.main for s in idx["evidence"]["role_skillset"].get(r, ()) if s not in order]
        order += [s["id"] for s in rng.sample(self.std["skillset"], len(self.std["skillset"])) if s["id"] not in order]
        out = []
        for i, sid in enumerate(order[:rng.randint(*SKILLSET_COUNT[person.band])]):
            ss = idx["skillset_by_id"][sid]
            months = total_m if i == 0 else rng.randint(max(1, total_m // 10), max(1, total_m * 7 // 10))
            since = BASE_DATE - timedelta(days=round(months * 30.44))
            out.append({"skillset": ss, "job": idx["job"][ss["job_id"]], "grade": grade,
                        "level": skillset_level(months / 12, ss_rows[sid]), "career": ym_text(months),
                        "granted": rand_date(rng, min(max(person.hired, since, date(2015, 1, 1)), BASE_DATE),
                                             BASE_DATE).isoformat()})
        return out

    def _assignments(self, hired: date, person: Person) -> None:
        """발령 이력: 입사일~기준일을 n개 구간으로 나누고, 그 연도에 쓰인 팀을 고른다. 최신순.
        마지막 발령의 종료는 현재(70%) 또는 미래 날짜(정리: 종료 시점을 과거·현재·미래로).
        수행업무 칸은 실제 샘플 형식: `[출처 꼬리표]` 머리줄 + `- 항목 — 역할` 1~3줄.
        역할(assignment_item)은 LLM 전부 생성, 꼬리표·근거 없음 사유·항목은 DB 저장 X.
        역할이 붙는 출처는 본인 작성 프로젝트·PMS뿐이고, 그 항목은 발령 기간에 겹친 본인 프로젝트명을 먼저 쓴다."""
        rng = self.rng
        days = (BASE_DATE - hired).days
        n = min(_clamp(days / 365 * rng.uniform(0.8, 1.5), 1, 48), max(1, days // 30))   # 근속에 비례 (#170)
        cuts = sorted(rng.sample(range(1, days), n - 1)) if n > 1 else []
        starts = [hired] + [hired + timedelta(days=c) for c in cuts]
        sources, weights = zip(*ASSIGNMENT_SOURCES.items())
        rows = []
        for i, s in enumerate(starts):
            if i + 1 < len(starts):
                end_d = starts[i + 1] - timedelta(days=1)
                end = end_d.isoformat()
            else:
                end_d = rand_date(rng, BASE_DATE + timedelta(days=30), BASE_DATE + timedelta(days=730))
                end = "현재" if rng.random() < 0.7 else end_d.isoformat()
            teams = [t for t in self.std["team"] if t["from_year"] <= s.year <= (t["to_year"] or BASE_DATE.year)]
            team = rng.choice(teams or self.std["team"])
            form = self.pick("team", team)
            if team not in teams:                                     # 그해 쓰인 팀이 없다 (1999년 이전) → 정책: 판단 불가
                form = dataclasses.replace(form, gold="HR_REVIEW:UNDECIDABLE")
            elif "TM-UNIT-DROP" in form.rules:                        # 단위만 다른 팀은 사용 연도가 안 겹친다 → 발령 연도로 하나
                form = dataclasses.replace(form, gold=team["id"])
            work = ""
            if rng.random() < ASSIGNMENT_FILLED:
                src = rng.choices(sources, weights)[0]
                if src == NO_EVIDENCE:
                    work = f"[{NO_EVIDENCE} · {rng.choice(NO_EVIDENCE_REASONS).format(d=rng.randint(1, 29), n=rng.randint(1, 30))}]"
                else:
                    with_role = src in ROLE_SOURCES
                    k = rng.randint(1, 3)
                    overlap = sorted({p.project["name"] for p in person.rows
                                      if p.start <= end_d and (p.end or BASE_DATE) >= s}) if with_role else []
                    known = rng.sample(overlap, min(k, len(overlap)))
                    fields, fallback = [], {}
                    for j in range(1, k + 1):
                        if j > len(known):
                            fields.append(f"i{j}")
                            fallback[f"i{j}"] = rng.choice(WORK_ITEMS)
                        if with_role:
                            fields.append(f"r{j}")
                            fallback[f"r{j}"] = rng.choice(SHORT_ROLES)
                    sid = self.slot("assignment", {"team": team["name"], "source": src, "projects": known,
                                                   "fields": fields}, fallback)
                    lines = [f"[{src}]"]
                    for j in range(1, k + 1):
                        item = known[j - 1] if j <= len(known) else self.tok(sid, f"i{j}")
                        lines.append(f"- {item}" + (f" — {self.tok(sid, f'r{j}')}" if with_role else ""))
                    work = "<br>".join(lines)
            rows.append(([form.text, s.isoformat(), end, work], [("team", form)]))
        self.gold_table(["팀 이름", "시작일", "종료일", "수행업무 및 조직 맥락"], rows[::-1])

    def _project_rows(self, person: Person, shared_ids: set[str]) -> list[dict]:
        """프로젝트 행 칸·정답을 미리 만든다 (줄 번호는 _emit_projects에서). evidence = 원문에 보이는 기술·역할·도메인 ID"""
        built = []
        for part in sorted(person.rows, key=lambda p: p.start, reverse=True):
            project = part.project
            cells, golds = {}, {}
            for column, build in (("project", lambda: self.project_cell(part, project["id"] in shared_ids)),
                                  ("domain", lambda: self.domain_cell(project)),
                                  ("client", lambda: self.client_cell(project)),
                                  ("role", lambda: self.role_cell(project)),
                                  ("skills", lambda: self.skill_cell(project))):
                b = self.blank(column)
                cells[column], golds[column] = (b, []) if b is not None else build()
            sid = self.slot("achievement", {"project": project["name"], "business_type": project["business_type"],
                                            "roles": [self.v.names["role"][g[1]] for g in golds["role"]
                                                      if g[1] in self.v.names["role"]]},
                            {"text": "<br>".join(self.rng.sample(ACHIEVEMENT_FALLBACK, self.rng.randint(1, 2)))})
            self._visible_gold(part, cells, golds)
            ids = lambda col, p: {g for _, g, _ in golds[col] if isinstance(g, str) and g.startswith(p)}
            start, end = self.date_cells(part)
            built.append({"title": next(t for t, y in PERIOD_GROUPS if part.start.year >= y), "cells": cells,
                          "golds": golds, "sid": sid, "dates": (start, end),
                          "evidence": {"skills": ids("skills", "S"), "roles": ids("role", "R"), "domains": ids("domain", "D")}})
        return built

    def _emit_projects(self, built: list[dict]) -> None:
        header = ["프로젝트", "도메인", "고객사", "수행역할", "주요성과", "고객커버범위", "보유기술", "시작일", "종료일"]
        for title, _ in PERIOD_GROUPS:
            self.add(f"### {title}", "")
            group = [b for b in built if b["title"] == title]
            if not group:
                self.add("_(데이터 없음)_", "")
                continue
            self.add(row(header), "| " + " | ".join("---" for _ in header) + " |")
            for b in group:
                cells, golds = b["cells"], b["golds"]
                line = len(self.lines) + 1
                self.add(row([cells["project"], cells["domain"], cells["client"], cells["role"],
                              self.tok(b["sid"]), "-", cells["skills"], *b["dates"]]))
                for column in ("project", "domain", "client", "role", "skills"):
                    for i, (raw, gold, rules) in enumerate(golds[column]):
                        self.gold(column, line, raw, gold, rules, i)
                self.stats["프로젝트 행"] += 1
            self.add("")

    def _member_skills(self, person: Person, ms_rows: collections.Counter, used: set[str]) -> None:
        """보유기술 (#170): 프로젝트에서 쓴 기술과 같은 이름의 보유기술(query.member_skill_ids 와 같은 비교)은 반드시,
        그다음 관련 행(related_rows)이 있는 보유기술, 모자라면 아무 보유기술(관련 행 0 → 숙련도 최대 중).
        숙련도 = proficiency(전체 경력, 관련 행 수). 개수는 경력에 비례. 쓴 기술이 없을 때만 10% 데이터 없음."""
        rng, idx = self.rng, self.idx
        must = sorted({m for s in used for m in idx["s2ms"].get(s, ())})
        if not must and rng.random() < 0.10:
            self.add("_(데이터 없음)_", "")
            return
        n = max(len(must), _clamp(rng.triangular(2, 8, 4) + person.total_m / 12 * 0.8, 1, 92))
        rest = [m for m in rng.sample(sorted(ms_rows), len(ms_rows)) if m not in must]
        rest += [m for m in rng.sample(sorted(idx["member_skill_by_id"]), len(idx["member_skill_by_id"]))
                 if m not in must and m not in ms_rows]
        rows = []
        for ms in (must + rest)[:n]:
            rec = idx["member_skill_by_id"][ms]
            form = self.pick("member_skill", rec)
            rows.append(([rec["category"], form.text, proficiency(person.total_m / 12, ms_rows[ms])], [("member_skill", form)]))
        rng.shuffle(rows)
        self.gold_table(["분류", "기술", "숙련도"], rows)

    def _certifications(self, hired: date) -> None:
        """자격명만 표기 변형. 구분·발급기관은 자격명에 종속 (standard 값 그대로, 판정 X)."""
        rng = self.rng
        if rng.random() < 0.20:
            self.add("_(데이터 없음)_", "")
            return
        n = _clamp(rng.lognormvariate(math.log(2), 0.8), 1, 14)
        certs = rng.sample(self.std["certification"], n)
        if rng.random() < 0.1:
            certs.append(rng.choice(certs))                 # 같은 자격을 다시 딴 행 (같은 ID)
        rows = []
        for cert in certs:
            name = self.pick("certification", cert)
            rows.append(([name.text, cert["cert_type"], cert["issuer"],
                          rand_date(rng, hired - timedelta(days=365 * 3), BASE_DATE).isoformat()], [("cert_name", name)]))
        self.gold_table(["자격명", "구분", "발급기관", "취득일"], rows)

    def _activities(self, hired: date) -> None:
        """전문가활동: 구분·유형은 닫힌 값에서 고르고, 제목·설명은 LLM 전부 생성. 기간은 규칙 기반 랜덤."""
        rng = self.rng
        if rng.random() < 0.70:
            self.add("_(데이터 없음)_", "")
            return
        for _ in range(rng.randint(1, 4)):
            scope, kind = rng.choice(["사내", "대외"]), rng.choice(["강의", "기술자문", "기타"])
            start = rand_date(rng, hired, BASE_DATE)
            end = min(BASE_DATE, start + timedelta(days=rng.choice([0, 0, 1, 2, 30, 60])))
            title, desc = rng.choice(ACTIVITY_FALLBACK)
            sid = self.slot("activity", {"scope": scope, "type": kind}, {"title": title, "description": desc})
            self.add(f"**{self.tok(sid, 'title')}** _({scope} 전문가 활동 · {kind} · {start.isoformat()}~{end.isoformat()})_",
                     f"- {self.tok(sid, 'description')}", "")

    def _awards(self, hired: date) -> None:
        """포상: 제목·수여자·사유는 LLM 전부 생성, 날짜는 규칙 기반 랜덤."""
        rng = self.rng
        for _ in range(rng.randint(1, 4)):
            when = rand_date(rng, hired, BASE_DATE)
            title, by, reason = rng.choice(AWARD_FALLBACK)
            sid = self.slot("award", {"date": when.isoformat()}, {"title": title, "awarded_by": by, "reason": reason})
            self.add(f"- {self.tok(sid, 'title')} ({when.isoformat()} / {self.tok(sid, 'awarded_by')})",
                     f"  - {self.tok(sid, 'reason')}")


# ---------------------------------------------------------------------------
# LLM 전부 생성 칸 (데이터 정리 「LLM으로 전부 생성하기」)
# 키·모델은 .env: GENERATOR_LLM_API_KEY (필수), GENERATOR_LLM_MODEL, GENERATOR_LLM_URL (OpenAI 호환 chat/completions)
# 키가 없거나 답이 형식에 안 맞으면 fallback 문장을 쓴다 → 키 없이도 같은 구조의 프로필이 나온다
# ---------------------------------------------------------------------------

LLM_DEFAULTS = {"GENERATOR_LLM_URL": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
                "GENERATOR_LLM_MODEL": "gemini-2.5-flash"}
LLM_CACHE = os.path.join(ROOT, "out", "cache", "generate")      # 같은 질문은 다시 부르지 않는다 (재실행 결과 고정)

# 수행업무 출처 꼬리표 (데이터 정리 source: SELF_A / PEER / PMS / SELF_B / NONE). 비율은 실제 샘플 P01~P10 머리줄 306개
NO_EVIDENCE = "근거 없음"
ASSIGNMENT_SOURCES = {"본인 작성 · 프로젝트 수행이력": 0.63, "당시 조직 업무 · 동료 근거 기반 추정 · 본인 수행 미확인": 0.20,
                      "공식 PMS 투입이력": 0.11, "본인 작성 · 성과노트 과제": 0.03, NO_EVIDENCE: 0.03}
ROLE_SOURCES = {"본인 작성 · 프로젝트 수행이력", "공식 PMS 투입이력"}     # 이 출처만 `— 역할`이 붙는다
ASSIGNMENT_FILLED = 0.96                                                # 실제 샘플: 291행 중 280행
NO_EVIDENCE_REASONS = ["발령기간 {d}일(30일 미만), 동료 후보 {n}건이 동일 프로젝트 2명·기간 커버리지 기준을 충족하지 못함",
                       "동료 후보 {n}건이 있으나 기간 커버리지·공통근거 기준을 충족하지 못함"]
VERBOSE_TEMPLATES = ["프로젝트 전체 일정과 인력을 관리하며 고객 보고를 맡은 {role} 역할 수행",
                     "요구사항 분석부터 오픈까지 품질과 일정을 챙기는 {role} 역할을 맡음",
                     "고객사 담당자와 협의하며 업무 범위를 조율하는 {role}로 참여",
                     "현장 이슈를 정리하고 해결 방안을 마련하는 {role} 업무를 담당함"]
WORK_ITEMS = ["고객 요구사항 분석", "시스템 운영 지원", "신규 사업 제안", "프로젝트 관리", "품질 점검", "아키텍처 검토"]
SHORT_ROLES = ["사업관리자", "단위업무 PL", "PL", "개발 담당", "운영 담당", "PMO", "설계 담당", "품질 담당"]
ACHIEVEMENT_FALLBACK = ["주요 기능 적기 오픈", "운영 안정화 및 장애 감소", "고객 요구사항 반영 및 이슈 해결",
                        "처리 성능 개선", "품질 점검 체계 정착", "업무 자동화로 운영 부담 감소"]
COMPETENCY_FALLBACK = ["대규모 프로젝트를 일정과 품질 기준에 맞춰 수행한 경험", "고객 요구를 구조화해 해결 방안으로 연결하는 역량",
                       "운영 중 장애를 분석하고 재발을 막는 개선 경험", "신기술을 빠르게 익혀 업무에 적용하는 역량",
                       "여러 조직과 협업해 과제를 조율하는 커뮤니케이션 역량"]
ACTIVITY_FALLBACK = [("사내 기술 세미나 발표", "담당 기술의 적용 사례를 공유함"), ("신입 구성원 교육", "업무 기초 과정을 강의함"),
                     ("고객사 기술 자문", "시스템 개선 방향을 자문함")]
AWARD_FALLBACK = [("우수 제안상", "사업개발부문장", "신규 사업 수주에 기여"), ("프로젝트 공로상", "대표이사", "대형 프로젝트 성공적 완수"),
                  ("Best Architect상", "Tech센터장", "아키텍처 표준 수립에 기여"), ("고객 만족상", "사업부문장", "고객 만족도 향상에 기여")]

LLM_GUIDE = """너는 IT 서비스 회사(SK AX) 구성원의 가상 인사 프로필에서 자유 서술 칸을 채운다.
구성원 요약과 slots가 주어진다. slot마다 kind에 맞는 필드를 한국어로 쓴다 (기술 이름은 영문 그대로).
- 실제 인물 이름은 쓰지 않는다. 주어진 문맥(프로젝트·팀·스킬셋)에 맞게 쓴다
- '|' 기호와 줄바꿈은 쓰지 않는다. 여러 줄이 필요하면 "<br>"로 잇는다 (아래에서 허용한 칸만)
- 출력은 JSON 객체 하나만. slot id마다 아래 필드 이름을 그대로 키로 쓴다
  예: {"s0": {"text": "배치 처리 시간 30% 단축"}, "s1": {"i1": "운영 지원", "r1": "장애 대응 담당", "r2": "PL"}}

kind별 필드:
- achievement: text = 그 프로젝트의 주요성과 1~3개, "<br>"로 잇기 (예: 배치 처리 시간 30% 단축<br>오픈 후 장애 0건)
- assignment: context.fields에 있는 필드만 쓴다. iN = N번째 줄의 업무·과제 이름 (짧은 명사구),
  rN = N번째 줄에서 맡은 역할명 (짧게, 문장 아님. 예: 사업관리자, 단위업무 PL, 개발 담당).
  context.projects[N-1]이 있으면 그 프로젝트에서의 역할을 쓴다
- competency: c1, c2, c3 = 서로 다른 핵심역량 문장
- job_text: description = 스킬셋 설명 1~3개 ("• "로 시작, "<br>"로 잇기), level_reason = 레벨 사유 1~2개 (같은 형식)
- activity: title = 전문가활동 제목 (scope·type에 맞게), description = 활동 설명 한 문장
- award: title = 포상명, awarded_by = 수여자 (직책이나 조직명), reason = 수여 사유 한 문장
- role_verbose: text = 그 프로젝트에서 맡은 일을 길게 풀어 쓴 한 문장.
  context.role을 대소문자·띄어쓰기까지 글자 그대로 넣는다 (Ta면 Ta). 쉼표·슬래시·세미콜론·숫자(연도 포함)와 "규모"라는 단어는 쓰지 않는다
"""
LLM_CHUNK = 25
LLM_TYPO = "LLM-TYPO"
TYPO_CHUNK = 20          # 묶음이 크면 이름을 안 바꾸고 그대로 돌려준다 (gpt-4o-mini, 60개 묶음에서 70%)
TYPO_GUIDE = """아래 항목은 회사 인사 시스템의 표준 이름이다. 각 항목마다 사람이 손으로 입력하다 낼 법한 오타 표기를 1개씩 만든다.
- 글자 하나 빠짐·바뀜·중복, 이웃 글자 순서 뒤바뀜, 한글 받침 누락, 자판 실수 중 하나만
- 숫자(연도·차수·번호)와 기호는 그대로 둔다. 단어를 더하거나 빼지 않는다
- 뜻이 다른 실제 단어가 되지 않게 한다 (PM → PL 금지). 대소문자·띄어쓰기만 바꾸지 않는다
- 모든 항목을 반드시 원래 표기와 다르게 쓴다. 원래 이름을 그대로 돌려주면 안 된다
- 출력은 JSON 객체 하나만: {"항목 id": "오타 표기", ...}
  예: {"skill:S002": "Pyhton", "client:C02": "SK텔레곰", "team:T004": "Netwrok팀"}
"""
MULTILINE = {("achievement", "text"), ("job_text", "description"), ("job_text", "level_reason")}


def env(name: str) -> str | None:
    """환경 변수 → 저장소 루트 .env → 기본값."""
    if os.environ.get(name):
        return os.environ[name]
    path = os.path.join(ROOT, ".env")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                if line.startswith(f"{name}=") and line.split("=", 1)[1].strip():
                    return line.split("=", 1)[1].strip()
    return LLM_DEFAULTS.get(name)


def llm_json(prompt: str, retries: int = 6) -> dict | None:
    """OpenAI 호환 chat/completions 호출 → 답 속 JSON 객체. 키가 없거나 실패하면 None."""
    key = env("GENERATOR_LLM_API_KEY")
    if not key:
        return None
    model, url = env("GENERATOR_LLM_MODEL"), env("GENERATOR_LLM_URL")
    path = os.path.join(LLM_CACHE, hashlib.sha256(f"{model}\n{prompt}".encode()).hexdigest()[:32] + ".json")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    body = json.dumps({"model": model, "messages": [{"role": "user", "content": prompt}]}).encode()
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    # ponytail: 지수 백오프 최대 약 1분. 무료 등급 분당 한도에 자주 걸리면 --llm-workers를 줄인다
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=180) as r:
                content = json.loads(r.read())["choices"][0]["message"]["content"]
            data = json.loads(re.search(r"\{.*\}", content, re.S).group(0))
            break
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(2 ** attempt)
                continue
            print(f"\nLLM HTTP {e.code}: {e.read()[:200].decode(errors='replace')}")
            return None
        except (urllib.error.URLError, TimeoutError, KeyError, AttributeError, json.JSONDecodeError) as e:
            if attempt < retries:
                time.sleep(2 ** attempt)
                continue
            print(f"\nLLM 실패: {e}")
            return None
    os.makedirs(LLM_CACHE, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    return data


def _clean(kind: str, field: str, value) -> str | None:
    if not isinstance(value, str):
        return None
    v = re.sub(r"\s+", " ", value.replace("|", "/").replace("⟦", "").replace("⟧", "")).strip()
    if (kind, field) not in MULTILINE:
        v = re.sub(r"\s*<br\s*/?>\s*", " ", v)
    elif kind == "job_text":                                    # 목록 칸: 줄마다 `• `
        v = "<br>".join("• " + re.sub(r"^[•\-·*]\s*", "", x) for x in re.split(r"\s*<br\s*/?>\s*", v) if x.strip())
    if kind == "assignment":                       # ` — `는 전처리가 항목·역할을 나누는 구분자
        v = re.sub(r"\s*[—–]\s*", " ", v)
    if kind == "activity":
        v = v.replace("*", "").replace("_(", "(")
    if kind == "award" and field == "awarded_by":
        v = re.sub(r"[()]", "", v)
    return v or None


def _edit(a: str, b: str) -> int:
    """글자 편집 거리 (Levenshtein)."""
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i]
        for j, y in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (x != y)))
        prev = cur
    return prev[-1]


def _one_typo(name: str, typo: str, max_edit: int) -> bool:
    """단어 하나 안의 작은 오타인가: 단어 수 같음, 다른 단어 1개, 그 단어의 편집 거리 max_edit 이하."""
    a, b = name.split(), typo.split()
    diff = [(x, y) for x, y in zip(a, b) if x.lower() != y.lower()]
    return len(a) == len(b) and len(diff) == 1 and _edit(*diff[0]) <= max_edit


def build_typos(std: dict, cfg: dict, workers: int) -> dict:
    """표준명마다 LLM 오타 후보 1개 → 코드 검사를 통과한 것만 {(섹션, ID): 오타}.
    검사: 숫자 그대로, 비교 키가 다름(대소문자·띄어쓰기만 다른 것 제외), | 줄바꿈 없음,
          단어 수 그대로이고 바뀐 단어는 하나, 그 단어 안 글자 차이 max_edit 이하 (Platform → Palette, 단어 빠짐 제외).
    다른 ID와 겹치는지·전처리가 쪼개는지는 쓸 때 Variants._usable이 본다."""
    items = [(sec, r["id"], r["name"]) for sec in VARIANT_SECTIONS for r in std[sec]
             if len(make_key(r["name"])) >= cfg["min_key_length"]]
    ask = lambda part: llm_json(TYPO_GUIDE + "\n" + json.dumps({f"{sec}:{i}": n for sec, i, n in part}, ensure_ascii=False)) or {}
    answers = {}
    for _ in range(2):          # 그대로 돌려줬거나 빠진 항목은 한 번 더 묻는다
        todo = [x for x in items if not isinstance(answers.get(f"{x[0]}:{x[1]}"), str)
                or make_key(answers[f"{x[0]}:{x[1]}"]) == make_key(x[2])]
        with concurrent.futures.ThreadPoolExecutor(workers) as pool:
            for got in pool.map(ask, [todo[i:i + TYPO_CHUNK] for i in range(0, len(todo), TYPO_CHUNK)]):
                answers.update({k: v for k, v in got.items() if isinstance(v, str) and k in {f"{a}:{b}" for a, b, _ in todo}})
    out, bad = {}, collections.Counter()
    for sec, i, name in items:
        t = answers.get(f"{sec}:{i}")
        if not isinstance(t, str) or not t.strip() or re.search(r"[|\n⟦⟧]", t):
            bad["답 없음"] += 1
            continue
        t, k, k0 = nfc(t), make_key(t), make_key(name)
        if k == k0:
            bad["대소문자·띄어쓰기만 다름"] += 1
        elif re.findall(r"\d+", t) != re.findall(r"\d+", name):
            bad["숫자 바뀜"] += 1
        elif not _one_typo(name, t, cfg["max_edit"]):
            bad["단어 바뀜·빠짐·여러 곳"] += 1
        else:
            out[(sec, i)] = t
    print(f"LLM 오타 후보: {len(out)}/{len(items)}개 통과 (탈락 {dict(bad)})")
    return out


def _answer(s: dict, answers: dict) -> dict:
    got = answers.get(s["id"]) if isinstance(answers.get(s["id"]), dict) else {}
    if isinstance(got.get(s["kind"]), dict):          # {"s0": {"assignment": {...}}}처럼 한 겹 더 감싼 답
        got = got[s["kind"]]
    if len(s["fallback"]) == 1 and len(got) == 1:      # 칸이 하나면 키 이름이 달라도 받는다 ({"필드": …})
        got = {next(iter(s["fallback"])): next(iter(got.values()))}
    return got


def fill_slots(text: str, trace: list[dict], slots: list[dict], use_llm: bool) -> tuple[str, list[dict], collections.Counter]:
    """구성원 한 명의 자리표를 LLM 답(형식이 맞을 때) 또는 fallback으로 바꾼다."""
    stats = collections.Counter()
    answers = {}
    # 한 번에 칸이 많으면 모델이 앞쪽만 쓰고 멈춘다 (gpt-4o-mini: 100칸 중 46칸) → LLM_CHUNK칸씩 나눠 부른다
    # 답에서 빠지거나 필드가 틀린 칸(주요성과에 item·role)은 한 번 더 묻는다
    for _ in range(2 if use_llm else 0):
        todo = [s for s in slots if not all(isinstance(_answer(s, answers).get(f), str) for f in s["fallback"])]
        for i in range(0, len(todo), LLM_CHUNK):
            part = todo[i:i + LLM_CHUNK]
            prompt = LLM_GUIDE + "\nslots:\n" + json.dumps(
                [{"id": s["id"], "kind": s["kind"], "context": s["context"]} for s in part], ensure_ascii=False)
            got = llm_json(prompt)
            stats["LLM 호출 성공" if got else "LLM 호출 실패·키 없음"] += 1
            answers.update(got or {})
    values = {}
    for s in slots:
        got = _answer(s, answers)
        for field, fb in s["fallback"].items():
            v = _clean(s["kind"], field, got.get(field))
            chk = s["check"]
            if v and (chk.get("contains", "") not in v or (chk.get("forbid") and re.search(chk["forbid"], v))):
                v = None
            stats["LLM 칸" if v else "fallback 칸"] += 1
            if not v:
                stats[f"fallback:{s['kind']}.{field}"] += 1
            values[f"⟦{s['id']}:{field}⟧"] = v or fb
    swap = lambda t: re.sub(r"⟦s\d+:\w+⟧", lambda m: values[m.group(0)], t)    # 값에는 | ·줄바꿈이 없다 (_clean)
    return swap(text), [{**t, "raw": swap(t["raw"])} for t in trace], stats


# ---------------------------------------------------------------------------
# 실행
# ---------------------------------------------------------------------------

def build_index(std: dict) -> dict:
    idx = {
        "client": {c["id"]: c for c in std["client"]},
        "project": {p["id"]: p for p in std["project"]},
        "skill": {s["id"]: s for s in std["skill"]},
        "domain": {d["id"]: d for d in std["domain"]},
        "job": {j["id"]: j for j in std["job"]},
        "tech_category": std["tech_category"],
        "member_skill": collections.defaultdict(list),     # 분류 이름 → standard 보유기술
        "group": collections.defaultdict(list),
        "roles": std["role"],
    }
    for m in std["member_skill"]:
        idx["member_skill"][m["category"]].append(m)
    idx["member_skill_by_id"] = {m["id"]: m for m in std["member_skill"]}
    idx["job_grade"] = {g["id"]: g for g in std["job_grade"]}
    idx["skillset_by_id"] = {s["id"]: s for s in std["skillset"]}
    idx["evidence"] = load_yaml("config", "evidence.yml")          # 프로젝트 행 → 스킬셋 근거 (#170)
    # 프로젝트 기술(S…) → 같은 이름의 보유기술(MS…). 챗봇 query.member_skill_ids 와 같은 비교 (이름 끝 Framework 뗌)
    key = lambda n: re.sub(r"frameworks?$", "", make_key(n))
    by_key: dict[str, list[str]] = collections.defaultdict(list)
    for m in std["member_skill"]:
        by_key[key(m["skill"])].append(m["id"])
    idx["s2ms"] = {s["id"]: by_key[key(s["skill"])] for s in std["skill"] if key(s["skill"]) in by_key}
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
    for column in ("project", "client", "role", "skills", "domain"):  # 프로젝트 행 칸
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
            elif len(golds) > 1:              # 전처리가 다른 역할을 합친 경우 (예: AI 엔지니어 + 시스템 엔지니어) → mention 원문 조각의 정답
                problems["정답이 둘 이상인 mention (원문 조각 정답 사용)"] += 1
                golds = list(dict.fromkeys(t["gold"] for t in hits if key_of(t["raw"]) == m["key"])) or golds[:1]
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
    ap.add_argument("--count", type=int, default=500, help="구성원 수")
    ap.add_argument("--out", default=os.path.join(ROOT, "data", "generated"))
    ap.add_argument("--gold", default=os.path.join(ROOT, "data", "gold", "gold_normalize.jsonl"))
    ap.add_argument("--seed", type=int, help="난수 seed (기본: variant_rules.yml의 meta.seed)")
    ap.add_argument("--prefix", default="V", help="파일 ID 접두어 (시험용 T → T001.md)")
    ap.add_argument("--seeds", nargs="+", default=[os.path.join(ROOT, "generator", "variant_seeds.yml")],
                    help="별칭 파일들 (합쳐서 검증). 시험용은 개발용 + 비공개 시험용")
    ap.add_argument("--known-gold", help="이 정답지에 없던 표기를 unseen: true로 표시 (시험용: 개발용 정답지)")
    ap.add_argument("--no-llm", action="store_true", help="LLM을 부르지 않고 fallback 문장만 (구조 확인용)")
    ap.add_argument("--llm-workers", type=int, default=2, help="LLM 동시 호출 수 (무료 등급은 분당 한도가 낮다)")
    ap.add_argument("--llm-typo", action="store_true", help="LLM 오타 표기를 섞는다 (variant_rules.yml llm_typo, 개발용·시험용 모두)")
    args = ap.parse_args()

    std = _standard()                     # 이름 칸을 name으로 맞춘 standard (전처리와 같은 값)
    rules = load_yaml("generator", "variant_rules.yml")
    seeds = {"schema_version": 1, "aliases": []}
    for path in args.seeds:
        with open(path, encoding="utf-8") as f:
            part = yaml.safe_load(f)
        if part.get("schema_version") != 1:
            raise SystemExit(f"{path}: schema_version이 1이 아님")
        seeds["aliases"] += part.get("aliases") or []
    validate_seeds(seeds, std, rules)
    for sec in VARIANT_SECTIONS + ("row",):
        for r in rules[sec]:
            if r.get("level"):
                RULE_LEVEL[r["id"]] = r["level"]
    RULE_LEVEL[LLM_TYPO] = rules["llm_typo"]["level"]
    typos = None
    if args.llm_typo:
        if args.no_llm or not env("GENERATOR_LLM_API_KEY"):
            raise SystemExit("--llm-typo는 LLM 키가 필요합니다 (.env GENERATOR_LLM_API_KEY)")
        typos = build_typos(std, rules["llm_typo"], args.llm_workers)

    rng = Random(rules["meta"]["seed"] if args.seed is None else args.seed)
    idx = build_index(std)
    variants = Variants(rng, std, rules, seeds, typos)

    # 0. 상위 15곳: 고객사 행의 60%. C80(SK AX)은 사내 프로젝트에만 나오므로 뺀다
    top_clients = set(rng.sample(sorted(c["id"] for c in std["client"] if c["id"] != "C80"), 15))
    seeded_projects = {a["standard_id"] for a in seeds["aliases"] if a["entity_type"] == "project"}

    people = make_people(rng, args.prefix, args.count)
    shared, solo = assign_projects(rng, std, people, top_clients, seeded_projects, variants.final_client, rules["dates"])

    os.makedirs(args.out, exist_ok=True)
    stats: collections.Counter = collections.Counter()
    writer = Writer(rng, std, rules, variants, idx, stats)
    drafts = [writer.write(person, shared) for person in people]       # 난수는 여기까지만 (LLM 결과와 무관)
    use_llm = not args.no_llm and bool(env("GENERATOR_LLM_API_KEY"))
    print(f"LLM 전부 생성 칸: {'LLM ' + env('GENERATOR_LLM_MODEL') if use_llm else 'fallback 문장 (키 없음 또는 --no-llm)'}")
    trace_all = []
    with concurrent.futures.ThreadPoolExecutor(args.llm_workers) as pool:
        filled = pool.map(lambda d: fill_slots(*d, use_llm), drafts)
        for i, (person, (text, trace, s)) in enumerate(zip(people, filled), 1):
            with open(os.path.join(args.out, f"{person.pid}.md"), "w", encoding="utf-8") as f:
                f.write(text)
            trace_all.extend(trace)
            stats.update(s)
            if use_llm:
                print(f"\r{i}/{len(people)}명", end="", flush=True)
    if use_llm:
        print()
    print("  " + ", ".join(f"{k} {stats[k]}" for k in ("LLM 호출 성공", "LLM 호출 실패·키 없음", "LLM 칸", "fallback 칸") if stats[k]))
    fb = sorted(((k[9:], v) for k, v in stats.items() if k.startswith("fallback:")), key=lambda x: -x[1])
    if fb:
        print("  fallback 칸 종류: " + ", ".join(f"{k} {v}" for k, v in fb))

    summarize(people, shared, solo, top_clients, trace_all, stats)
    known = None
    if args.known_gold:
        with open(args.known_gold, encoding="utf-8") as f:
            known = {(g["field"], make_key(g["raw"])) for g in map(json.loads, f)}
    build_gold(args.out, [p.pid for p in people], trace_all, args.gold, known)
    print(f"→ {args.out}, {args.gold}")


if __name__ == "__main__":
    main()
