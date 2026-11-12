# JevRA AI

## 실행 방식
```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python src/preprocess/run.py <프로필.md> --out out
```

## 폴더 구조
```text
JevRA-AI/
├─ .github/                   # PR·이슈 템플릿, Jira 연동 워크플로
├─ README.md
├─ requirements.txt
├─ .env.example               # API 키 이름만 (값은 비움)
├─ .gitignore
├─ docs/
│  └─ normalization_policy.md # 정규화 기준
├─ config/                    # 시스템이 읽는 것
│  └─ standard.yml            # 표준 목록
├─ generator/                 # 가상 데이터 생성 전용 (시스템은 안 읽음)
│  ├─ variant_rules.yml       # 표기 변형 규칙
│  ├─ variant_seeds.yml       # 별칭 파일
│  └─ generate.py             # 가상 프로필 생성 스크립트
├─ src/                       # 시스템 코드
│  └─ preprocess/
│     ├─ parser.py            # P1 파싱: 프로필 Markdown → 표 행
│     ├─ preprocess.py        # P2·P3 전처리: 정리값·비교용 키·mention
│     └─ run.py               # 실행 진입점
└─ data/
   ├─ generated/              # 가상 프로필 V001.md ~ V200.md
   └─ gold/                   # 정답지 gold_normalize.jsonl
```

## 주의 사항
- API 키는 .env에만, 저장소에 올리지 않음
- 샘플 프로필(P01~P10)은 올리지 않음
- 정답지(data/gold/)는 평가에만 사용
