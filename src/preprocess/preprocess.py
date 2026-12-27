"""P2·P3. 전처리: 파싱된 행 → 칸마다 원문 · 정리값 · 비교용 키 → mention

P2 공통 정리: HTML 엔티티 복원, 복수 값 분리, 자리표시 값 → 빈 값, 비교용 키
P3 칸별 정리: 고객사 법인·관리 꼬리표 분리, 프로젝트 연도·차수·사업 유형·접미 추출,
              역할 핵심어·상세·직책 분리, 기술 버전 분리, 날짜 YYYY-MM-DD 통일과 오류 표시

칸 구분은 데이터 정리(v 3.0) 문서의 색을 따른다.
  Jev 판정(빨강): 프로젝트·고객사·역할·기술(프로젝트 행)·도메인·팀·직무·직무등급·스킬셋·보유기술·자격명 → mention
  전처리만(노랑): 날짜·경력·목록 쪼개기, 발령 이력 수행업무의 역할
  그대로(초록): 판정 값에 종속된 회사 표준값 (직무 정의·스킬셋 범위·보유기술 분류·자격 구분·발급기관)
  DB 저장 X(회색): 고객커버범위·버전·수행업무의 항목·꼬리표·병합 프로젝트 → 출력하지 않음

원문은 절대 덮어쓰지 않는다. 판단이 필요한 것은 표시만 하고 Jev 단계로 넘긴다.
"""
from __future__ import annotations

import contextlib
import functools
import html
import json
import os
import re
import threading
import unicodedata
from datetime import date
from typing import Iterator

import yaml

from src.preprocess.parser import ASSIGNMENT_COLUMNS, PROJECT_COLUMNS, PROJECT_PERIODS, ParsedProfile, TableRow

# 저장소 구조: src/preprocess/preprocess.py → config/standard.yml (환경변수 STANDARD_PATH로 바꿀 수 있음)
STANDARD_PATH = os.environ.get(
    "STANDARD_PATH",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "config", "standard.yml"),
)


NAME_FIELDS = {"member_skill": "skill", "tech_category": "category"}   # 표 이름과 다른 이름 칸

class _StandardLock:
    """요청끼리는 함께 읽고, 갱신은 진행 중인 요청이 끝난 뒤 단독으로 적용한다.
    갱신을 기다리는 동안 새 요청은 기다린다 (같은 스레드의 중첩 읽기는 통과). 같은 스레드의 중첩 갱신은 허용한다."""

    def __init__(self):
        self.condition = threading.Condition()
        self.readers = 0
        self.writer: int | None = None
        self.waiting = 0
        self.local = threading.local()

    def depth(self) -> int:
        return getattr(self.local, "depth", 0)

    @contextlib.contextmanager
    def read(self) -> Iterator[None]:
        with self.condition:
            nested = self.depth() > 0
            while self.writer is not None or (self.waiting and not nested):
                self.condition.wait()
            self.readers += 1
            self.local.depth = self.depth() + 1
        try:
            yield
        finally:
            with self.condition:
                self.readers -= 1
                self.local.depth -= 1
                self.condition.notify_all()

    @contextlib.contextmanager
    def write(self) -> Iterator[None]:
        owner = threading.get_ident()
        with self.condition:
            nested = self.writer == owner
            if not nested:
                if self.depth() > 0:   # 자기 읽기가 끝나기를 영원히 기다리게 된다
                    raise RuntimeError("standard_snapshot 안에서는 표준을 갱신할 수 없음 (교착)")
                self.waiting += 1
                try:
                    while self.writer is not None or self.readers:
                        self.condition.wait()
                    self.writer = owner
                finally:
                    self.waiting -= 1
        try:
            yield
        finally:
            if not nested:
                with self.condition:
                    self.writer = None
                    self.condition.notify_all()


_standard_lock = _StandardLock()


def standard_snapshot():
    """한 요청/파이프라인이 같은 표준·별칭·캐시 버전을 끝까지 사용한다. with 또는 데코레이터로 쓴다."""
    return _standard_lock.read()


def standard_update():
    """표준·BE 별칭 갱신 잠금. 같은 스레드의 중첩 갱신은 허용한다. with 또는 데코레이터로 쓴다."""
    return _standard_lock.write()


@functools.lru_cache(maxsize=None)
def _standard() -> dict:
    """standard.yml 전체. 없으면 바로 오류 (조용히 내장 규칙으로 돌면 역할·기술 이름이 잘못 쪼개진다)."""
    if not os.path.exists(STANDARD_PATH):
        raise FileNotFoundError(f"standard.yml 없음: {os.path.normpath(STANDARD_PATH)} (STANDARD_PATH로 지정)")
    with open(STANDARD_PATH, encoding="utf-8") as f:
        if STANDARD_PATH.endswith(".json"):          # BE에서 받아 저장한 목록 (standards.py). YAML로 읽으면 제어문자에서 실패
            std = json.load(f) or {}
        else:
            std = yaml.load(f, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader)) or {}
    return prepare_standard(std)


def prepare_standard(std: dict) -> dict:
    """읽기와 갱신 검증이 같은 변환을 사용한다. 호출자가 소유한 목록을 변환한다."""
    # v3.0은 이름 칸이 표 이름과 같다 (client.client, skill.skill …, 보유기술은 member_skill.skill)
    # → 코드 공통 이름 칸 name으로 맞춘다
    for section, items in std.items():
        field = NAME_FIELDS.get(section, section)
        for x in items or []:
            if isinstance(x, dict) and "name" not in x and field in x:
                x["name"] = x[field]
    # v3.0은 프로젝트 도메인을 project_domain으로 분리 → 후보 설명용으로 project.domain_id에 다시 붙인다
    domains = {r["project_id"]: r["domain_id"] for r in std.get("project_domain") or []}
    for p in std.get("project") or []:
        p.setdefault("domain_id", domains.get(p["id"]))
    return std


def standard_names(section: str) -> tuple[str, ...]:
    return tuple(x["name"] for x in _standard().get(section) or [] if isinstance(x, dict) and x.get("name"))



# ---------------------------------------------------------------------------
# P2. 공통 정리
# ---------------------------------------------------------------------------

PLACEHOLDERS = {
    "", "-", "–", "—", ".", "n/a", "na", "null", "none",
    "해당사항 없음", "해당사항없음", "해당 없음", "해당없음", "없음", "미기재", "미정", "비대상",
}

QUOTE_MAP = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "`": "'"})


def clean_text(value: str) -> str:
    """HTML 엔티티 복원, 유니코드 정규화(NFKC), 따옴표 통일, 공백 정리."""
    v = html.unescape(value or "")
    v = unicodedata.normalize("NFKC", v).translate(QUOTE_MAP)
    v = re.sub(r"\s+", " ", v).strip()
    return v


def is_placeholder(value: str) -> bool:
    return clean_text(value).lower() in PLACEHOLDERS


def tidy(value: str) -> str | None:
    """그대로 저장하는 자유 입력 칸: HTML 엔티티·공백만 정리. 빈 값이면 None.
    clean_text와 달리 NFKC를 하지 않는다 (standard 표기 `SK㈜` 등이 바뀌지 않게)."""
    v = re.sub(r"\s+", " ", html.unescape(value or "")).strip()
    return None if is_placeholder(v) else v


def given_values(values: list) -> list[str]:
    """폼 입력의 배열 칸: 항목 하나 = 값 하나 (구분자로 쪼개지 않음). 빈 값은 뺀다."""
    return [str(v).strip() for v in values if v is not None and not is_placeholder(str(v))]


def make_key(value: str) -> str:
    """비교용 키: 소문자, 공백·꾸밈 기호 제거.
    이름의 일부인 기호는 남긴다: `+` `#` (C++ / C#), `&` (SKC&C), `.` (Vue.js, .NET).
    양 끝의 `.`은 문장부호로 보고 지운다."""
    v = clean_text(value).lower()
    return re.sub(r"[^0-9a-z가-힣+#&.]", "", v).strip(".")


# 구분자 숨기기: 예외 이름(TCP/IP, Weights & Biases)과 괄호 안은 쪼개지 않는다
_HIDE = str.maketrans({"/": "\0", "&": "\1", ",": "\2"})
_SHOW = str.maketrans({"\0": "/", "\1": "&", "\2": ","})


def hide_separators(text: str, keep: list[str]) -> str:
    def hide(m):
        return m.group(0).translate(_HIDE)
    for kw in sorted(keep, key=len, reverse=True):
        text = re.sub(rf"(?<![A-Za-z]){re.escape(kw)}(?![A-Za-z])", hide, text, flags=re.I)
    return re.sub(r"\([^)]*\)", hide, text)


def show_separators(text: str) -> str:
    return text.translate(_SHOW)


def text_list(value: str) -> list[str] | None:
    """`• 줄<br>• 줄` 같은 목록 칸 → 줄 목록 (글머리표 제거). 비면 None."""
    items = [re.sub(r"^[•\-·*]\s*", "", clean_text(x)) for x in split_lines(value)]
    items = [x for x in items if not is_placeholder(x)]
    return items or None


def split_lines(value: str) -> list[str]:
    """셀 안 줄바꿈(<br>)으로 나누기. HTML 엔티티를 먼저 풀어 둔다: 클라이언트 템플릿은 `&`를 `&amp;`로 쓰는데
    그대로 두면 기술 칸 `;` 구분자에 걸려 `X &amp` + 빈 조각으로 깨진다 (역할 칸 `;` 상세도 같음)."""
    return [p for p in re.split(r"<br\s*/?>", html.unescape(value or ""), flags=re.I)]


def split_multi(value: str, seps: str) -> list[str]:
    """복수 값 분리. seps는 정규식. <br>은 항상 구분자로 본다."""
    parts: list[str] = []
    for chunk in split_lines(value):
        parts.extend(re.split(seps, chunk))
    return [p.strip() for p in parts if not is_placeholder(p)]


def base_item(raw: str) -> dict:
    return {"raw": raw, "clean": clean_text(raw), "key": make_key(raw)}


def dedupe(items: list[dict]) -> list[dict]:
    seen, out = set(), []
    for it in items:
        if it["key"] and it["key"] not in seen:
            seen.add(it["key"])
            out.append(it)
    return out


# ---------------------------------------------------------------------------
# P3. 칸별 정리
# ---------------------------------------------------------------------------

# 고객사 ------------------------------------------------------------------

LEGAL_FORMS = [
    (r"\(\s*주\s*\)|㈜", "주식회사"),
    (r"주식회사", "주식회사"),
    (r"\(\s*유\s*\)|유한회사", "유한회사"),
    (r"\(\s*사\s*\)|사단법인", "사단법인"),
    (r"\(\s*재\s*\)|재단법인", "재단법인"),
    (r"\bco\.?,?\s*ltd\.?|\binc\.?(?=\s|$)|\bcorp\.?(?=\s|$)", "주식회사(영문)"),
]
ADMIN_TAGS = r"\(\s*사용금지[^)]*\)|[-_\s]*사용금지(?:_?폐업)?|\(\s*폐업\s*\)"


def preprocess_client(raw: str) -> dict:
    item = base_item(raw)
    name = item["clean"]

    admin = re.findall(ADMIN_TAGS, name)
    name = re.sub(ADMIN_TAGS, " ", name)

    legal = None
    for pattern, label in LEGAL_FORMS:
        if re.search(pattern, name, flags=re.I):
            legal = legal or label
            name = re.sub(pattern, " ", name, flags=re.I)
    name = clean_text(name)

    item.update({
        "name": name,                                   # 법인 표기·관리 꼬리표를 뺀 이름
        "legal_form": legal,                            # 주식회사 / 사단법인 ...
        "admin_tags": [clean_text(a).strip("-_ ") for a in admin],  # 사용금지·폐업 등
        "key": make_key(name),                          # 조회 키는 이름 기준
    })
    return item


# 사내 프로젝트 판별: 원문에 수행사 칸이 없다. 수행사 = 직원의 소속사이므로 고객사가 자사면 사내.
OWN_COMPANY = ["SK AX", "SKAX", "에스케이에이엑스", "에스케이씨앤씨", "SK C&C", "SKC&C", "SKCC"]   # SK AX = standard C80 (구 SK C&C)
# 자사인지 원문만으로 못 가르는 표기 → HR 검토
#   고객사 공통: 특정 고객이 없는 공통 과제
#   SK(주)는 standard에서 일반 고객사(C01)라 외부로 본다 (자사는 C80 SK AX)
INTERNAL_UNCLEAR = ["고객사 공통", "공통고객사"]


def internal_status(clients: list[dict]) -> bool | None:
    """True = 사내, False = 외부, None = HR 검토."""
    if not clients:
        return None
    own = {make_key(x) for x in OWN_COMPANY}
    unclear = {make_key(x) for x in INTERNAL_UNCLEAR}
    keys = {c["key"] for c in clients}
    if keys & unclear:
        return None
    if keys <= own:
        return True
    return None if keys & own else False      # 자사 + 외부 고객사가 같이 있으면 HR


def preprocess_clients(raw: str | list) -> list[dict]:
    # 고객사 칸의 복수 값은 " / " (앞뒤 공백 있는 슬래시)로 구분된다. 폼 입력(배열)은 그대로
    parts = given_values(raw) if isinstance(raw, list) else split_multi(raw, r"\s+/\s+")
    return dedupe([preprocess_client(p) for p in parts])


# 프로젝트 ---------------------------------------------------------------

YEAR_PATTERNS = [
    r"(?<!\d)((?:19|20)\d{2})(?!\d)년?",    # 2009, 2024년
    r"'(\d{2})(?!\d)년?",                    # '17, '24년
    r"(?<![\d'])(\d{2})년",                 # 24년, 08년
]
STAGE_PATTERNS = [
    r"(?<!\d)(\d{1,2})\s*차(?![년세기])",                     # 1차, _2차 (차년도·차세대·차기 제외)
    r"(?<!\d)(\d{1,2})\s*단계",                               # 2단계
    r"(?<![A-Za-z])Ph(?:ase)?\s*[-.]?\s*(\d+|[IVX]+)(?![A-Za-z])",  # Phase II, Ph2
]
ROMAN = {"I": 1, "II": 2, "III": 3, "IV": 4, "V": 5, "VI": 6, "VII": 7, "VIII": 8, "IX": 9, "X": 10}
# 사업 유형어 패턴 → standard.yml project.business_type (구축 / 운영 / 고도화).
# 여러 개면 이름에서 가장 뒤에 나온 말이 사업 유형 (`고도화 시스템 유지보수` → 운영, `구축 기반 기능 개선` → 고도화).
# 공백은 복합어 안에서만 허용한다 (`안전 환경`의 `전환` 오탐 방지).
# None = standard에 대응 유형 없음 (구매·사용료 계약 등) → business_type null, Jev가 문맥으로 판단
PROJECT_TYPES = {
    r"차세대": "구축", r"구축": "구축", r"전환": "구축", r"이관": "구축", r"마이그레이션": "구축",
    r"PoC": "구축", r"개발(?!자)": "구축",
    r"고도화": "고도화", r"개선": "고도화", r"증설": "고도화",
    r"운영": "운영", r"(?<![A-Za-z])(?:ITO|MA)(?![A-Za-z])": "운영", r"유지\s*보수": "운영", r"유지\s*관리": "운영", r"기술\s*지원": "운영",
    r"컨설팅": None, r"구매": None, r"사용료": None, r"상면": None,
}


def _find_types(name: str) -> list[tuple[int, str, str | None]]:
    """(끝 위치, 유형어, standard 유형) 목록, 이름 속 순서대로."""
    found = [(m.end(), re.sub(r"\s+", "", m.group(0)), label)
             for p, label in PROJECT_TYPES.items() for m in re.finditer(p, name, flags=re.I)]
    return sorted(found)
PROJECT_CODE = r"[_\s]?\d{6,}$"             # 이름 끝 사업 코드 (예: _20031141)
# 이름 끝 `_분석설계`, `-WF1팀`, `_SFDC` 같은 짧은 꼬리. 키는 그대로 두고 판정 문맥으로만 쓴다.
# ponytail: 12자 이하·괄호 없음·사업 유형어 없음만 보는 휴리스틱, 오탐이 문제되면 접미 사전으로
PROJECT_SUFFIX = r"(?:_|\s*-\s*)([^_\-()]{1,12})$"


def _to_year(token: str) -> int:
    y = int(token)
    if y < 100:
        y += 2000 if y <= 50 else 1900
    return y


def _find_stage(name: str) -> tuple[int | None, str | None]:
    """차수. 여러 개면 가장 뒤의 것 (`09년 4차 AFE 스토리지 2차` → 2, 앞의 4차는 투자 회차)."""
    found = [m for p in STAGE_PATTERNS for m in re.finditer(p, name, flags=re.I)]
    if not found:
        return None, None
    m = max(found, key=lambda x: x.start())
    tok = m.group(1).upper()
    return (int(tok) if tok.isdigit() else ROMAN.get(tok)), m.group(0).strip()


def _find_suffix(name: str) -> str | None:
    m = re.search(PROJECT_SUFFIX, name)
    if not m or not name[: m.start()].strip():
        return None
    suffix = m.group(1).strip()
    if (not suffix or re.search(r"[\[\]]", suffix)
            or _find_types(suffix)
            or _find_stage(suffix)[1] == suffix                    # `_2차`는 stage로 간다
            or re.match(r"[A-Za-z]-[a-z]", name[m.start() - 1: m.start() + 2])):  # Front-end 같은 합성어
        return None
    return suffix


def preprocess_project(raw: str) -> dict:
    item = base_item(raw)
    name = item["clean"]

    code = re.search(PROJECT_CODE, name)
    if code:
        name = name[: code.start()].strip()

    year = None
    name_wo_year = name
    for pattern in YEAR_PATTERNS:
        m = re.search(pattern, name)
        if m:
            year = _to_year(m.group(1))
            name_wo_year = clean_text(name[: m.start()] + " " + name[m.end():]).strip("_ ")
            break

    stage, stage_raw = _find_stage(name)
    suffix = _find_suffix(name)
    found = _find_types(name)
    types = list(dict.fromkeys(t for _, t, _ in found))
    labels = {label for _, _, label in found if label}
    business_type = found[-1][2] if found else None

    # program 비교용 이름: 사업 유형·연도·차수를 모두 뺀다 (program = 같은 고객사 + 이 키가 같음)
    program_name = name
    # ponytail: 부분 문자열 제거라 `개발자`류 오탐 가능, `개발(?!자)`만 막아 둠
    for pattern in YEAR_PATTERNS + STAGE_PATTERNS + list(PROJECT_TYPES):
        program_name = re.sub(pattern, " ", program_name, flags=re.I)

    # 하위 모듈·과제 꼬리를 뺀 이름 (같은 엔티티 후보 비교용, 원문·정리값·suffix는 그대로)
    name_wo_suffix = name[: len(name) - len(suffix)].rstrip("_- ") if suffix else name

    item.update({
        "name": name,
        "year": year,                                   # 이름에서 뽑은 연도 (없으면 null)
        "name_without_year": name_wo_year,
        "stage": stage,                                 # 차수 (1차·2단계·Phase II → 정수). 다르면 다른 ID
        "stage_raw": stage_raw,
        "suffix": suffix,                               # 이름 끝 꼬리. 원문·정리값·키에서 지우지 않고 문맥으로만
        "project_types": types,                         # 이름 속 유형어 원문 (판정 문맥용)
        "business_type": business_type,                 # standard 값 (구축/운영/고도화) 또는 null
        "business_type_ambiguous": len(labels) > 1,     # 서로 다른 standard 유형이 같이 있음 → Jev 확정
        "project_code": code.group(0).strip("_ ") if code else None,
        "key": make_key(name),
        "key_without_year": make_key(name_wo_year),
        "key_without_suffix": make_key(name_wo_suffix),
        "program_name_key": make_key(program_name),     # 고객사 ID와 합쳐 program_key가 된다
    })
    return item


# 역할 -------------------------------------------------------------------

ROLE_SLASH_KEEP = ["UI/UX", "AI/ML"]   # 역할 이름 속 `/` (standard.yml 역할 이름에 있는 것도 자동 추가)

ROLE_CORES = [  # 긴 것부터 검사. 영문 풀이는 약어로. standard.yml 역할 이름이 이보다 먼저 검사된다.
    # standard 역할의 영문·한글 다른 표기 → standard 역할 이름
    ("Backend Developer", "백엔드 개발자"), ("Back-end Developer", "백엔드 개발자"),
    ("Frontend Developer", "프론트엔드 개발자"), ("Front-end Developer", "프론트엔드 개발자"),
    ("Mobile Developer", "모바일 개발자"), ("Data Engineer", "데이터 엔지니어"),
    ("Data Analyst", "데이터 분석가"), ("AI Engineer", "AI/ML 엔지니어"), ("ML Engineer", "AI/ML 엔지니어"),
    ("DevOps Engineer", "DevOps 엔지니어"), ("데브옵스 엔지니어", "DevOps 엔지니어"),
    ("Infrastructure Engineer", "인프라 엔지니어"), ("Infra Engineer", "인프라 엔지니어"),
    ("Security Engineer", "보안 엔지니어"), ("QA Engineer", "QA/테스트 엔지니어"),
    ("Test Engineer", "QA/테스트 엔지니어"), ("UI/UX Designer", "UI/UX 디자이너"),
    ("Operations Engineer", "운영 엔지니어"), ("Technical Support Engineer", "기술지원 엔지니어"),
    ("Business Analyst", "BA"), ("Database Administrator", "DBA"),
    ("Project Management Officer", "PMO"), ("Project Manager", "PM"),
    ("Project Leader", "PL"), ("Project Lead", "PL"),
    ("Application Architect", "AA"), ("Technical Architect", "TA"), ("Data Architect", "DA"),
    ("Quality Assurance", "QA"),
    ("사업관리자", "사업관리"), ("사업관리", "사업관리"), ("사업 관리", "사업관리"),
    ("PMO", "PMO"), ("PM", "PM"), ("PL", "PL"),
    ("DBA", "DBA"), ("AA", "AA"), ("TA", "TA"), ("DA", "DA"), ("QA", "QA"),
    ("SA", "SA"), ("BA", "BA"),
    ("Architect", "Architect"), ("아키텍트", "Architect"),
    ("컨설턴트", "컨설턴트"), ("개발리더", "개발리더"), ("개발자", "개발자"),
    ("Engineer", "엔지니어"), ("엔지니어", "엔지니어"),
    # 동의어: 바로 풀리는 것만. 역할 약어가 같이 있으면 위에서 먼저 잡힌다 (`개발 PL` → PL)
    ("품질관리", "QA"), ("개발", "개발자"), ("운영", "운영자"),
]
# 역할 칸에 들어온 사업 서술문: 연도·기간·규모 표현이 있거나 너무 길면
# ponytail: 연도 패턴 + 25자 휴리스틱, 오탐이 보이면 기준 조정
DESCRIPTION = r"(?:19|20)\d{2}\s*~|\d{2,4}\s*년(?!\s*차)|규모"   # "10년차"는 연차 표기 (서술문 아님)
# 직책·직급: 역할이 아니므로 떼어 title에 둔다
TITLES = ["본부장", "실장", "팀장", "파트장", "그룹장", "수석", "책임", "선임", "부장", "차장", "과장", "대리", "사원"]


def preprocess_role(part: str, extra: str | None = None) -> dict:
    """part: 역할 하나, extra: `;` 뒤 상세 (같은 줄의 역할 모두에 붙는다)."""
    raw = f"{part}; {extra}" if extra else part
    item = base_item(raw)
    text = clean_text(part)

    titles = [t for t in TITLES if t in text]
    for t in titles:
        text = clean_text(text.replace(t, " "))

    title_only = bool(titles) and not text   # 팀장·수석처럼 직책만 → 정책상 역할 아님 (EXCLUDED)
    core, detail = None, text
    for token, label in role_cores():
        # 영문 약어만 단어 경계를 본다 (`DB컨설턴트`의 컨설턴트는 잡혀야 함)
        pat = rf"(?<![A-Za-z]){re.escape(token)}(?![A-Za-z])" if token.isascii() else re.escape(token)
        m = re.search(pat, text, flags=re.I)
        if m:
            core = label
            detail = clean_text(text[: m.start()] + " " + text[m.end():]).strip("() ")
            break
    detail = "; ".join(d for d in (detail, clean_text(extra or "")) if d) or None

    item.update({
        "role_core": core,          # 역할 핵심어 (없으면 null → 정규화에서 판단)
        "detail": detail,           # 총괄·운영·인프라 등 범위
        "titles": titles,           # 떼어 낸 직책·직급 (판정에 쓰지 않음)
        "title_only": title_only,   # 직책만 있음 (팀장) ↔ 핵심어 없는 새 역할 (SQL튜너) 구분용
        "is_description": False,
    })
    return item


@functools.lru_cache(maxsize=None)
def role_cores() -> list[tuple[str, str]]:
    """standard.yml 역할 이름(긴 것부터) → 내장 동의어 순으로 검사."""
    std = sorted(standard_names("role"), key=len, reverse=True)
    return [(n, n) for n in std] + ROLE_CORES


def _is_description(text: str) -> bool:
    """기간·규모가 든 사업 서술문만. 맡은 일을 문장으로 풀어 쓴 역할(RL-VERBOSE)은 역할로 판정한다 (정책: 문장 속 역할)."""
    return bool(re.search(DESCRIPTION, text))


def description_item(raw: str) -> dict:
    """사업 서술문은 쪼개거나 핵심어를 찾지 않고 통째로 넘긴다."""
    return {**base_item(raw), "role_core": None, "detail": None, "titles": [],
            "title_only": False, "is_description": True}


def preprocess_roles(raw: str | list) -> list[dict]:
    if isinstance(raw, list):                # 폼 입력: 항목 하나 = 역할 하나 (`,` `/`로 쪼개지 않음, `;` 뒤는 상세)
        items = []
        for value in given_values(raw):
            head, _, extra = (clean_text(x) for x in value.partition(";"))
            items.append(description_item(value) if _is_description(head)
                         else preprocess_role(head, extra or None))
        return merge_same_core(dedupe(items))
    if is_placeholder(raw):                  # `N/A`를 `/`에서 쪼개기 전에 칸 전체로 본다
        return []
    items = []
    for line in split_lines(raw):
        head, _, extra = (clean_text(x) for x in line.partition(";"))   # `;` 뒤는 역할이 아니라 상세
        if extra and _is_description(extra):   # `PM, PL; 2018~2024 SKT …` → 역할 + 서술문 따로
            items.append(description_item(extra))
            extra = ""
        # 서술문이 섞인 줄은 ` / `로 먼저 나눈다: `2018~2024 SKT … 수행 / PM / 매년 30억 이상 규모` → 서술문 · PM · 서술문
        # 서술문 조각은 쉼표로 쪼개지 않는다 (`SKT, KT 사업 수행`)
        mixed = bool(re.search(DESCRIPTION, head))
        keep = ROLE_SLASH_KEEP + [n for n in standard_names("role") if "/" in n]
        for chunk in (re.split(r"\s+/\s+", head) if mixed else [head]):
            if mixed and _is_description(chunk):
                items.append(description_item(chunk))
                continue
            for part in re.split(r"\s*[,/]\s*", hide_separators(chunk, keep)):
                part = show_separators(part)
                if is_placeholder(part):
                    continue
                items.append(description_item(part) if _is_description(part)
                             else preprocess_role(part, extra or None))
    return merge_same_core(dedupe(items))


def merge_same_core(items: list[dict]) -> list[dict]:
    """같은 핵심어는 한 조각으로 (`운영 PM<br>PM` → PM 하나, 상세 `운영`).
    participation_role의 (참여, 역할) 유일 제약 때문. 합쳐진 원문은 merged_raws에 남긴다.
    핵심어가 standard 역할이 아닌 일반어(엔지니어·개발자·컨설턴트 등)면 상세까지 같을 때만 합친다
    (`AI 엔지니어<br>시스템 엔지니어`는 다른 역할)."""
    out, by_core = [], {}
    std = set(standard_names("role"))
    for it in items:
        core = it["role_core"] if it["role_core"] in std else (it["role_core"], it["detail"])
        first = by_core.get(core) if it["role_core"] else None
        if first is None:
            out.append({**it, "merged_raws": []})
            if it["role_core"]:
                by_core[core] = out[-1]
            continue
        first["merged_raws"].append(it["raw"])
        details = [d for d in (first["detail"], it["detail"]) if d]
        first["detail"] = "; ".join(dict.fromkeys(details)) or None
        first["titles"] = list(dict.fromkeys(first["titles"] + it["titles"]))
    return out


# 도메인 (닫힌 값: 정규화 X, 쪼개기만) --------------------------------------

def preprocess_domains(raw: str | list) -> list[str]:
    # "유통/물류/서비스"는 값 하나, "미디어/콘텐츠 / 통신"은 공백 있는 슬래시로 나뉜 두 값. 폼 입력(배열)은 그대로
    parts = given_values(raw) if isinstance(raw, list) else split_multi(raw, r"\s+/\s+")
    return list(dict.fromkeys(parts))


# 기술 --------------------------------------------------------------------

# 이름 속 `/` `&` (standard.yml 기술 이름에 구분자가 있으면 자동 추가)
SKILL_KEEP = ["TCP/IP", "F/W", "S/W", "H/W", "G/W", "UI/UX", "I/O", "A/S", "CI/CD", "PL/SQL"]
SKILL_SEPARATORS = r"\s*[,;·/]\s*|\s+&\s+"         # `&`는 앞뒤 공백 있을 때만 (SKC&C 보호)
SKILL_VERSION = r"\s+v?(\d+(?:\.\d+)*[a-z]?)$"     # Java 8, Oracle 19c, Python 3.11


@functools.lru_cache(maxsize=None)
def _numbered_skills() -> frozenset[str]:
    """숫자가 이름의 일부인 표준 기술 (AhnLab V3, OAuth 2.0, Amazon Route 53) → 버전으로 떼지 않는다."""
    return frozenset(make_key(n) for n in standard_names("skill") if re.search(SKILL_VERSION, n, flags=re.I))


def preprocess_skill(raw: str) -> dict:
    """끝의 `등`(`Java 등`, `C/java등`)은 지운다. 버전은 키에서만 뗀다 (버전은 DB 저장 X).
    단, 숫자까지가 표준 이름이면 그대로 둔다 (AhnLab V3 ≠ AhnLab)."""
    item = base_item(raw)
    item["clean"] = re.sub(r"\s*등$", "", item["clean"])
    m = re.search(SKILL_VERSION, item["clean"], flags=re.I)
    if m and make_key(item["clean"]) in _numbered_skills():
        m = None
    name = item["clean"][: m.start()].strip() if m else item["clean"]
    item.update({"name": name, "key": make_key(name)})
    return item


def preprocess_skills(raw: str | list) -> list[dict]:
    """칸 구분: `,` `/` `&` `<br>` (+ `;` `·`). 예외 이름과 괄호 안(SDDC(SDN/SDC))은 유지. 폼 입력(배열)은 그대로."""
    if isinstance(raw, list):
        return dedupe([preprocess_skill(p) for p in given_values(raw)])
    if is_placeholder(raw):                  # `N/A`를 `/`에서 쪼개기 전에 칸 전체로 본다
        return []
    keep = SKILL_KEEP + [n for n in standard_names("skill") if re.search(r"[/&,]", n)]
    parts = []
    for line in split_lines(raw):
        parts += [show_separators(p).strip() for p in re.split(SKILL_SEPARATORS, hide_separators(line, keep))]
    return dedupe([s for p in parts if not is_placeholder(p) and (s := preprocess_skill(p))["key"]])


# 기간 -------------------------------------------------------------------

ONGOING = {"현재", "진행중", "진행 중", "재직중", "present", "now"}
DATE_PATTERNS = [
    (r"(\d{4})[-./](\d{1,2})[-./](\d{1,2})", "day"),
    (r"(\d{4})(\d{2})(\d{2})", "day"),
    (r"(\d{4})[-./](\d{1,2})", "month"),
    (r"(\d{4})(\d{2})", "month"),
    (r"(\d{4})", "year"),
]
DURATION = r"(?:(\d+)\s*년)?\s*(?:(\d+)\s*개월)?"
PRECISION_LEN = {"day": 10, "month": 7, "year": 4}   # YYYY-MM-DD 앞에서 정밀도만큼


def preprocess_date(raw: str) -> dict:
    """값은 `YYYY-MM-DD` (date 타입). 월·연도만 있으면 1일·1월 1일로 채우고 precision에 남긴다."""
    v = clean_text(raw)
    out = {"raw": raw, "value": None, "precision": None, "ongoing": False,
           "duration_months": None, "error": None}
    if is_placeholder(v):
        return out
    if v.lower() in ONGOING:
        out["ongoing"] = True
        return out
    for pattern, precision in DATE_PATTERNS:
        m = re.fullmatch(pattern, v)
        if m:
            parts = [int(x) for x in m.groups()] + [1, 1]
            try:
                out["value"] = date(parts[0], parts[1], parts[2]).isoformat()
                out["precision"] = precision
            except ValueError:
                out["error"] = "날짜 값 오류"
            return out
    m = re.fullmatch(DURATION, v)
    if m and any(m.groups()):               # "1년 3개월": 기간만 있고 날짜 없음
        out["duration_months"] = int(m.group(1) or 0) * 12 + int(m.group(2) or 0)
        return out
    out["error"] = "날짜 형식 오류"
    return out


def check_period(start: dict, end: dict) -> list[str]:
    errors = []
    for label, d in (("시작일", start), ("종료일", end)):
        if d["error"]:
            errors.append(f"{label} {d['error']}")
    if start["value"] is None and not start["error"] and start["duration_months"] is None:
        errors.append("시작일 빈 값")
    if start["value"] and end["value"]:
        cut = min(PRECISION_LEN[start["precision"]], PRECISION_LEN[end["precision"]])   # 덜 정밀한 쪽에 맞춰 비교 (2024-03-15 ~ 2024-03은 정상)
        if start["value"][:cut] > end["value"][:cut]:
            errors.append("시작일이 종료일보다 늦음")
    return errors


# ---------------------------------------------------------------------------
# 프로젝트 수행이력 행
# ---------------------------------------------------------------------------

MERGED_TAG = r"\[동일 기간 병합 프로젝트\]"   # 병합 프로젝트 줄은 DB 저장 X → 주요성과에서 뺀다


def preprocess_career_row(row: TableRow) -> dict:
    c = {PROJECT_COLUMNS.get(k, k): v for k, v in row.cells.items()}

    # 주요성과(자유 입력, 판정 X): 줄마다 공백·엔티티 정리, 빈 줄·병합 줄은 뺀다
    lines = [tidy(x) for x in split_lines(c.get("achievement", "")) if not re.search(MERGED_TAG, x)]
    achievement = "<br>".join(x for x in lines if x) or None

    start = preprocess_date(c.get("start_date", ""))
    end = preprocess_date(c.get("end_date", ""))
    project_raw = c.get("project", "")
    errors = check_period(start, end)
    if is_placeholder(project_raw):
        errors.append("프로젝트명 빈 값")
    clients = preprocess_clients(c.get("client", ""))
    roles = preprocess_roles(c.get("role", ""))
    project = None if is_placeholder(project_raw) else preprocess_project(project_raw)
    internal = internal_status(clients)

    return {
        "row_id": row.source_ref,                       # 원문 위치 (파일 ID:줄 번호)
        "file_id": row.file_id,
        "line": row.line,
        "period_group": PROJECT_PERIODS.get(row.subsection or "", row.subsection),
        "project": project,
        "domains": preprocess_domains(c.get("domain", "")),
        "clients": clients,
        "roles": roles,
        "skills": preprocess_skills(c.get("skills", "")),
        "achievement": achievement,
        "start_date": start,
        "end_date": end,
        "is_internal": internal,        # True면 고객사 관계를 만들지 않는다
        "flags": {
            "internal_unclear": internal is None,
            "business_type_ambiguous": bool(project) and project["business_type_ambiguous"],
            "multi_client": len(clients) > 1,
            "duration_only": start["duration_months"] is not None,   # 시작일 칸에 `N년 M개월` (형식 6%, 오류 아님)
            "role_unresolved": any(r["role_core"] is None and not r["is_description"] and not r["title_only"]
                                   for r in roles),
            "role_title_only": any(r["title_only"] for r in roles),         # 직책만 (팀장)
            "role_is_description": any(r["is_description"] for r in roles),  # 역할 칸에 사업 서술문
        },
        "errors": errors,
    }


# ---------------------------------------------------------------------------
# 발령 이력: 팀 이름은 Jev 판정, 수행업무 칸은 역할(assignment_item)만 저장
# ---------------------------------------------------------------------------

# 수행업무 칸: 출처 꼬리표 머리줄 아래 항목 줄들 (실제 샘플 형식)
#   [본인 작성 · 프로젝트 수행이력]<br>- 세스코 차세대 시스템 구축 — 사업관리자<br>[근거 없음 · 사유]
# 역할(assignment_item)은 ` — ` 오른쪽만. 꼬리표·근거 없음 사유·항목은 DB 저장 X
ROLE_DASH = r"\s[—–]\s"


def assignment_items(value: str) -> list[str]:
    out = []
    for line in split_lines(value):
        line = clean_text(line)
        if not line or re.fullmatch(r"\[.*\]", line):        # 꼬리표 머리줄
            continue
        parts = re.split(ROLE_DASH, line, maxsplit=1)
        role = tidy(parts[1]) if len(parts) == 2 else None     # 역할 없는 줄 (동료 추정·성과노트)
        if role:
            out.append(role)
    return out


def preprocess_assignment_row(row: TableRow) -> dict:
    c = {ASSIGNMENT_COLUMNS.get(k, k): v for k, v in row.cells.items()}
    start = preprocess_date(c.get("start_date", ""))
    end = preprocess_date(c.get("end_date", ""))
    team = _raw(row, "팀 이름")
    return {
        "row_id": row.source_ref,
        "team": None if team is None else base_item(team),
        "assignment_item": assignment_items(c.get("context", "")),
        "start_date": start,
        "end_date": end,                # 현재 → value None, ongoing True
        "is_current": end["ongoing"],
        "errors": check_period(start, end),
    }


# ---------------------------------------------------------------------------
# 프로필 · 보유역량: 직무·직무등급·스킬셋·보유기술은 Jev 판정 (mention), 날짜·경력·목록은 전처리만
# ---------------------------------------------------------------------------

def _item(value: str | None) -> dict | None:
    return None if value is None else base_item(value)


def _level(value: str) -> int | None:
    m = re.search(r"\d+", clean_text(value))
    return int(m.group(0)) if m else None


def _years(value: str) -> float | None:
    """`27.0년` → 27.0"""
    m = re.search(r"\d+(?:\.\d+)?", clean_text(value))
    return float(m.group(0)) if m else None


def _months(value: str) -> int | None:
    """`15년 0개월` → 180"""
    m = re.fullmatch(DURATION, clean_text(value))
    return int(m.group(1) or 0) * 12 + int(m.group(2) or 0) if m and any(m.groups()) else None


def _raw(row: TableRow, *names: str) -> str | None:
    """초록 칸: 원문 그대로 (앞뒤 공백만 제거). 머리글 이름이 표마다 달라 후보를 여러 개 받는다."""
    for n in names:
        if n in row.cells:
            v = row.cells[n].strip()
            return None if is_placeholder(v) else v
    return None


def preprocess_profile_career(rows: list[TableRow]) -> dict | None:
    if not rows:
        return None
    r = rows[0]
    return {"row_id": r.source_ref, "total_years": _years(r.cells.get("전체 경력", "")),
            "tenure_years": _years(r.cells.get("근속연수", ""))}


def preprocess_profile_job(r: TableRow) -> dict:
    career = _raw(r, "직무별 경력")
    return {"row_id": r.source_ref, "job": _item(_raw(r, "직무")), "job_grade": _item(_raw(r, "직무등급")),
            "skillset": _item(_raw(r, "스킬셋")), "level": _level(r.cells.get("스킬셋 수준", "")),
            "career": career, "career_months": _months(career or ""),
            "granted_date": preprocess_date(r.cells.get("스킬셋 부여일", "")),
            "job_definition": _raw(r, "직무 표준 정의"), "skillset_scope": _raw(r, "스킬셋 표준 역할 범위")}


def preprocess_member_job(r: TableRow) -> dict:
    career = _raw(r, "경력")
    return {"row_id": r.source_ref, "job": _item(_raw(r, "직무")), "job_grade": _item(_raw(r, "직무등급")),
            "skillset": _item(_raw(r, "스킬셋")), "level": _level(r.cells.get("스킬셋레벨", "")),
            "career": career, "career_months": _months(career or ""),
            "description": text_list(r.cells.get("설명", "")),
            "level_reason": text_list(r.cells.get("레벨사유", ""))}


def preprocess_member_skill(r: TableRow) -> dict:
    """기술은 Jev 판정 (standard member_skill), 분류는 기술에 종속이라 문맥으로만 쓴다."""
    return {"row_id": r.source_ref, "category": _raw(r, "분류"), "skill": _item(_raw(r, "기술")),
            "proficiency": _raw(r, "숙련도")}


# ---------------------------------------------------------------------------
# 자격 및 전문활동
# ---------------------------------------------------------------------------

def preprocess_certification(r: TableRow) -> dict:
    """자격명은 Jev 판정 대상. 발급기관은 자격증 표준에 종속(데이터 정리 v3.0)이라 판정하지 않고 문맥으로만 쓴다."""
    name, issuer = r.cells.get("자격명", ""), r.cells.get("발급기관", "")
    return {"row_id": r.source_ref,
            "name": None if is_placeholder(name) else base_item(name),
            "cert_type": _raw(r, "구분"),
            "issuer": None if is_placeholder(issuer) else preprocess_client(issuer),
            "acquired_date": preprocess_date(r.cells.get("취득일", ""))}


def preprocess_activity(file_id: str, a: dict) -> dict:
    """괄호 안: `사내 전문가 활동 · 강의 · 2026-04-10~2026-04-10`.
    클라이언트 템플릿 표는 기간이 따로 (`period`), `구분 · 유형` 칸은 `사내 · 강의` 또는 `발표`처럼 구분이 빠질 수 있다."""
    parts = [clean_text(p) for p in a["meta"].split("·")]
    scope = next((s for s in ("사내", "대외") if parts[0].startswith(s)), None)
    if "period" in a:
        period, kinds = a["period"], parts[1:] if scope else parts
    else:                                    # 구분·유형이 빠질 수 있어 마지막 조각이 날짜면 기간으로 본다
        rest = parts[1:] if scope else parts
        dated = bool(rest) and preprocess_date(clean_text(rest[-1]).partition("~")[0])["value"] is not None
        period, kinds = (rest[-1], rest[:-1]) if dated else ("", rest)
    start_raw, _, end_raw = clean_text(period).partition("~")
    start, end = preprocess_date(start_raw), preprocess_date(end_raw)
    return {"row_id": f"{file_id}:{a['line']}", "title": tidy(a["title"]), "scope": scope,
            "activity_type": kinds[0] if kinds and kinds[0] else None,
            "start_date": start, "end_date": end,
            "description": _joined(a["description"]),
            "errors": check_period(start, end) + ([] if scope else ["사내/대외 구분 없음"])}


def _joined(lines: list[str]) -> str | None:
    """자유 입력 여러 줄: 줄마다 정리, 빈 줄 빼고 줄바꿈으로 잇는다."""
    return "\n".join(x for x in map(tidy, lines) if x) or None


AWARD_HEAD = r"(.+?)\s*\((\d{4}[-./]\d{1,2}[-./]\d{1,2})(?:\s*/\s*(.+))?\)\s*$"   # 제목 (날짜 / 수여자)


def preprocess_award(file_id: str, a: dict) -> dict:
    if "date" in a:   # 클라이언트 템플릿 표: 포상명·수상일·수여 주체가 칸으로 나뉨
        return {"row_id": f"{file_id}:{a['line']}", "title": tidy(a["head"]),
                "award_date": preprocess_date(a["date"]), "awarded_by": tidy(a["by"]),
                "reason": _joined(a["reasons"]), "errors": []}
    m = re.match(AWARD_HEAD, a["head"])
    return {"row_id": f"{file_id}:{a['line']}",
            "title": tidy(m.group(1) if m else a["head"]),              # tidy는 ㈜ 등 standard 표기를 유지
            "award_date": preprocess_date(m.group(2) if m else ""),
            "awarded_by": tidy(m.group(3)) if m and m.group(3) else None,
            "reason": _joined(a["reasons"]),
            "errors": [] if m else ["제목 (날짜 / 수여자) 형식 아님"]}


# ---------------------------------------------------------------------------
# mention: Jev가 판정할 값 하나하나 (유형, 원문, 정리값, 키, 문맥)
# ---------------------------------------------------------------------------

def _mention(kind, row_id, field, idx, item, context) -> dict:
    return {"mention_id": f"{row_id}:{field}:{idx}", "type": kind, "row_id": row_id,
            "source_field": field, "fragment_index": idx,
            "raw": item["raw"], "clean": item["clean"], "key": item["key"],
            "attrs": {k: v for k, v in item.items() if k not in ("raw", "clean", "key")},
            "context": context}


def _context_date(d: dict) -> str | None:
    """문맥용 날짜: 원문 정밀도 그대로 (`2022-12` → 2022-12, 1일로 채운 값을 넘기지 않음)."""
    v = d["value"]
    return v[:7] if v and d["precision"] == "month" else v[:4] if v and d["precision"] == "year" else v


def build_mentions(pre: dict) -> list[dict]:
    """조각 하나 = mention 하나. 위치는 (row_id, source_field, fragment_index), fragment_index는 칸 안 순번(0부터).
    pre: preprocess_profile 결과 (표 이름 → 행들). 판정 대상은 docs/normalization_policy.md의 11개 칸."""
    mentions = []
    for r in pre["project"]:
        context = {  # 같은 행의 다른 칸 = 판정 문맥
            "project": r["project"]["clean"] if r["project"] else None,
            "clients": [c["name"] for c in r["clients"]],
            "domains": r["domains"],
            "start": _context_date(r["start_date"]),
            "end": _context_date(r["end_date"]),
            "ongoing": r["end_date"]["ongoing"],                     # 종료일 `현재` (end가 null인 빈칸과 구분)
            "duration_months": r["start_date"]["duration_months"],   # 시작일 칸에 `N년 M개월`만 있는 행
            "period_group": r["period_group"],
        }
        fields = [
            ("PROJECT", "project", [r["project"]] if r["project"] else []),
            ("CLIENT", "client", r["clients"]),
            # 사업 서술문·직책만 있는 조각은 역할 판정 대상이 아니다 (career_rows에는 남음)
            ("ROLE", "role", [x for x in r["roles"] if not x["is_description"] and not x["title_only"]]),
            ("SKILL", "skills", r["skills"]),
            ("DOMAIN", "domain", [base_item(d) for d in r["domains"]]),
        ]
        for kind, field, items in fields:
            mentions += [_mention(kind, r["row_id"], field, i, it, context) for i, it in enumerate(items)]
    for a in pre["assignment"]:
        if a["team"]:
            context = {"start": _context_date(a["start_date"]), "end": _context_date(a["end_date"]),
                       "ongoing": a["end_date"]["ongoing"]}
            mentions.append(_mention("TEAM", a["row_id"], "team", 0, a["team"], context))
    for j in pre["profile_job"] + pre["member_job"]:      # 두 표 모두 같은 기준 (행이 달라 mention_id도 다름)
        context = {f: j[f]["clean"] if j[f] else None for f in ("job", "job_grade", "skillset")}
        for kind, field in (("JOB", "job"), ("JOB_GRADE", "job_grade"), ("SKILLSET", "skillset")):
            if j[field]:
                mentions.append(_mention(kind, j["row_id"], field, 0, j[field], context))
    for s in pre["member_skill"]:
        if s["skill"]:
            mentions.append(_mention("MEMBER_SKILL", s["row_id"], "member_skill", 0, s["skill"],
                                     {"category": s["category"]}))
    for c in pre["certification"]:
        context = {"cert_type": c["cert_type"], "acquired": c["acquired_date"]["value"],
                   "name": c["name"]["clean"] if c["name"] else None,
                   "issuer": c["issuer"]["clean"] if c["issuer"] else None}
        if c["name"]:
            mentions.append(_mention("CERT_NAME", c["row_id"], "cert_name", 0, c["name"], context))
    return mentions


def source_rows(p: ParsedProfile) -> list[dict]:
    """source_row 테이블 그대로: 파싱한 모든 표 행의 원문 칸."""
    rows = (p.projects + p.assignments + p.formal_skills + p.job_skillsets
            + p.career_summary + p.profile_jobs + p.certifications)
    return [{"id": r.source_ref, "member_id": p.person_id, "file_id": r.file_id,
             "line": r.line, "section": r.section, "subsection": r.subsection, "cells": r.cells}
            for r in sorted(rows, key=lambda r: r.line)]


def preprocess_profile(p: ParsedProfile) -> dict:
    """출력 키 = 데이터 정리 문서의 테이블 이름 (+ source_rows, mentions)."""
    project = [preprocess_career_row(r) for r in p.projects]
    certification = [preprocess_certification(r) for r in p.certifications]
    out = {
        "file_id": p.file_id,
        "member_id": p.person_id,
        "source_rows": source_rows(p),
        "profile_career": preprocess_profile_career(p.career_summary),
        "profile_job": [preprocess_profile_job(r) for r in p.profile_jobs],
        "assignment": [preprocess_assignment_row(r) for r in p.assignments],
        "project": project,
        "core_competency": [{"row_id": f"{p.file_id}:{c['line']}", "sentence": clean_text(c["text"])}
                            for c in p.competencies],
        "member_job": [preprocess_member_job(r) for r in p.job_skillsets],
        "member_skill": [preprocess_member_skill(r) for r in p.formal_skills],
        "certification": certification,
        "expert_activity": [preprocess_activity(p.file_id, a) for a in p.activities],
        "award": [preprocess_award(p.file_id, a) for a in p.awards],
        "warnings": p.warnings,
    }
    out["mentions"] = build_mentions(out)
    return out
