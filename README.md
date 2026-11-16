# JevRA AI

프로필 데이터 전처리와 AI API 서버를 관리하는 저장소입니다.

현재 API 서버는 상태 확인용 `/health`를 제공하며,
전처리 기능과 API 서버의 연결은 이후 작업에서 진행합니다.

## 실행 환경

- Python 3.12 기준
- FastAPI, Uvicorn
- Docker

## 로컬 환경 준비

저장소 최상위 폴더에서 실행합니다.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

## 프로필 전처리 실행

```bash
python src/preprocess/run.py data/generated/*.md --out out     # MD 업로드
python src/preprocess/run.py 폼입력.json --out out              # 직접 입력(폼): 파싱 후 JSON 모양, 파싱 건너뜀
```

```text
프로필.md → out/parsed/<파일ID>.json        1차: 파싱 (원문 그대로 표 행으로 나눔)
         → out/preprocessed/<파일ID>.json  2차: 전처리 (정리값·비교용 키·mention)
```

## 정규화 실행 (전체 흐름)

프로필 하나를 넣으면 파싱부터 정규화 결과까지 한 번에 실행합니다 (LangGraph, `src/pipeline.py`).

```bash
python src/pipeline.py data/generated/V072.md --out out   # MD 업로드 (Jev 호출, .env 필요)
python src/pipeline.py 폼입력.json --out out               # 직접 입력(폼)
```

```text
parse → preprocess → judge ─(확신도 0.5~0.8 있음)→ retry → output
                           └─(없음)──────────────────────↗
out/parsed/<파일ID>.json · out/preprocessed/<파일ID>.json · out/normalized/<파일ID>.json
```

- judge: 별칭 → 호출 전 규칙 → 후보 → Jev 판정 / retry: 상위 후보로 좁혀 재질의 / output: 자동 반영·EXCLUDED·HR 분기
- 결과 형식과 분기 기준은 [docs/normalize_output.md](docs/normalize_output.md)에 있습니다.
- 판정 결과는 별칭(`out/alias/aliases.jsonl`)에 쌓여 같은 표기는 다음부터 Jev를 부르지 않습니다.

## 정규화 평가

```bash
python eval/candidates.py               # 호출 전 규칙 정확도·후보 적중률 (정답지 대조)
python eval/judge.py --target 100       # Jev 판정 소량 시험 (API 호출, .env의 TYPESAFE_API_KEY 필요)
python eval/judge.py --all --model jev  # 개발용 전체 평가: 기준값별 자동화율·자동 정밀도·위험 오류 (약 $1.2)
python eval/judge.py --report out/judge/all.jsonl   # 저장된 결과로 다시 집계 (호출 X)
python eval/pipeline.py                 # 통과 테스트: 200건 전체 흐름 → 흐름 오류·자동 처리 정밀도·HR 사유 (별칭 끔)
python -m unittest discover tests       # 단위 테스트 (네트워크 없이)
python eval/judge.py --target 100 --model gemini_decision   # 대체 모델만으로 시험 (GEMINI_API_KEY 필요)
```

- `data/test/`(시험용 프로필·정답지)는 최종 평가 1회용입니다. 개발 중에는 돌리지 않습니다. 생성 방법은 `generator/생성기준.md` 「시험용 데이터」.
- 응답은 `out/cache/judge/`에 저장되어, 같은 질문은 다시 호출하지 않습니다 (다시 돌리면 비용 0).
- Jev 호출이 실패하면 `config/models.yml`의 `fallback`(Gemini Decision)으로 교체 호출하고, 그래도 실패하면 HR 검토로 넘깁니다.
- 판정 순서: HR 별칭 → 호출 전 규칙 → 모델 별칭 → Jev. 별칭은 `out/alias/aliases.jsonl`에 쌓입니다 (모델 판정은 그 모델의 자동 확정 기준값 `thresholds.auto` 이상만). `eval/judge.py`는 외운 답을 막으려고 기본으로 별칭을 끄며, `--alias`로 켭니다.
- Gemini 무료 등급 키는 보낸 내용이 Google 학습에 쓰이므로 가상 프로필에만 씁니다. 실제 구성원 프로필은 유료 등급 키로만 보냅니다.

## API 서버 실행

```bash
python -m uvicorn main:app --host 0.0.0.0 --port 8000
curl http://localhost:8000/health   # {"status":"ok"}
```

현재 `/health`는 HTTP 서버 응답 여부만 확인합니다.
모델 실행, DB 연결, 외부 LLM API 호출 상태는 검사하지 않습니다.

## Docker 실행

```bash
docker build -t jevra-ai:local .
docker run -d --name jevra-ai-local -p 8001:8000 jevra-ai:local
curl http://localhost:8001/health   # {"status":"ok"}
```

- 컴퓨터에서 접속하는 포트: 8001 / 컨테이너 내부 서버 포트: 8000
- 로그: `docker logs jevra-ai-local`
- 중지·재시작: `docker stop jevra-ai-local` / `docker start jevra-ai-local`

현재 Docker 이미지는 기본 API 서버만 실행합니다.
전처리 코드와 관련 파일은 이후 연동 시 이미지에 추가합니다.

## 폴더 구조

```text
JevRA-AI/
├─ .github/                   # PR·이슈 템플릿, Jira 연동 워크플로
├─ README.md
├─ requirements.txt           # Python 의존성
├─ .env.example               # API 키 이름만 (값은 비움)
├─ .gitignore
├─ main.py                    # FastAPI 서버, 상태 확인 API
├─ Dockerfile                 # API 서버 이미지 빌드·실행 설정
├─ .dockerignore              # Docker 빌드 제외 파일
├─ docs/
│  ├─ normalization_policy.md # 정규화 기준
│  └─ normalize_output.md     # 정규화 결과 형식 (BE 공유용)
├─ config/                    # 시스템이 읽는 것
│  ├─ standard.yml            # 표준 목록
│  ├─ entity_types.yml        # Jev 판정 설정: 무엇을 물을지 (유형별 후보·문맥·기준)
│  └─ models.yml              # 판정 모델 설정: 누구에게 물을지 (모델 버전·확신도 기준값)
├─ generator/                 # 가상 데이터 생성 전용 (시스템은 안 읽음)
│  ├─ variant_rules.yml       # 표기 변형 규칙
│  ├─ variant_seeds.yml       # 규칙으로 못 만드는 표기 변형 seed
│  ├─ 생성기준.md              # 생성기 작성 기준
│  └─ generate.py             # 가상 프로필·정답지 생성 스크립트
├─ src/                       # 시스템 코드
│  ├─ pipeline.py             # 전체 흐름 (LangGraph): 파싱 → 전처리 → 판정 → 재질의 → 출력
│  ├─ preprocess/
│  │  ├─ parser.py            # P1 파싱: 프로필 Markdown → 표 행
│  │  ├─ preprocess.py        # P2·P3 전처리: 정리값·비교용 키·mention
│  │  └─ run.py               # 실행 진입점
│  └─ normalize/
│     ├─ candidates.py        # Jev 호출 전 규칙·후보 찾기
│     ├─ judge.py             # Jev 판정 호출 (행 단위 요청, 기술은 종류 → 기술 2단계)
│     ├─ alias.py             # 별칭: 이전 판정 재사용 (HR 판정 우선)
│     └─ decide.py            # 판정 후 분기 (자동 반영·재질의·HR) + 결과 형식
├─ eval/                      # 정답지 대조 평가 (시스템은 안 읽음)
│  ├─ candidates.py           # 규칙 정확도·후보 적중률
│  ├─ judge.py                # Jev 판정 평가 (기준값별 자동화율·위험 오류)
│  └─ pipeline.py             # 통과 테스트 (전체 흐름 + 정답지 대조)
├─ tests/                     # 단위 테스트 (Jev 클라이언트, 분기, 파이프라인)
└─ data/
   ├─ generated/              # 가상 프로필 V001.md ~ V200.md
   └─ gold/                   # 정답지 gold_normalize.jsonl
```

## 주의 사항

- API 키는 `.env`에서 관리하고 저장소에 올리지 않습니다. 변수 이름은 `.env.example`에 작성합니다.
- 현재 기본 API 서버 실행에는 별도 환경변수가 필요하지 않습니다.
- `.venv/`와 `__pycache__/`는 저장소에 올리지 않습니다.
- 샘플 프로필(P01~P10)은 저장소에 올리지 않습니다.
- 정답지(`data/gold/`)는 평가에만 사용합니다.
