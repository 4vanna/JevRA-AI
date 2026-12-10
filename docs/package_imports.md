# Python 패키지 import 전환과 검증 (#194, JEV-277)

## 사전 점검과 변경 계획

변경 전 기준은 develop `14afc40`이다. 먼저 단위 테스트 324개 성공(기존 1개 건너뜀), 개발용 추천 20개 사례의 수치 대조 통과를 확인했다. 샘플 V072의 파싱·전처리 JSON, 서버 OpenAPI·health·잘못된 입력 응답, 추천 평가 결과를 비교 기준으로 별도 저장했다.

사전 점검에서 단순 import 치환만으로는 아래 문제가 남는 것을 확인하고 함께 전환했다.

| 영향 지점 | 조치 |
|---|---|
| `judge`·`parser`·`pipeline` 등의 짧은 이름이 다른 모듈과 충돌 | `src.normalize.judge` 등 패키지 경로로 고정 |
| `alias`가 임계값을 조회하려고 `judge`를 역참조 | 모델 설정 함수를 `src.normalize.model_settings`로 이동, judge에서는 기존 함수 이름을 재노출 |
| aggregate/compare가 이름 사전을 얻으려고 agent를 역참조 | 캐시를 포함한 names 함수를 `src.chatbot.catalog`로 이동, agent에서도 같은 함수를 재노출 |
| 표준 갱신이 `sys.modules`의 짧은 이름으로 캐시를 찾음 | 정식 패키지 경로로 조회하고 새 설정/이름 모듈도 갱신 대상에 포함 |
| 테스트 mock이 옛 모듈 경로를 가리킴 | 실제 함수 조회 지점으로 변경, 기존 기대 응답은 유지 |
| eval/judge와 운영 judge의 이름 충돌 때문에 파일 경로로 동적 로드 | `from eval import judge as ej`와 `from src.normalize import judge`로 구분 |
| 직접 파일 실행이 그 파일의 폴더를 import 시작 경로로 사용 | 저장소 스크립트는 루트에서 `python -m ...`로 실행, 문서·subprocess 호출도 함께 변경 |

`src`, `src.chatbot`, `src.normalize`, `src.preprocess`, `eval`, `generator`, `tests`에 패키지 표시를 추가했다. import 경로 조작은 제거하고, 설정값·판정 식·추천 계산·API 요청/응답 스키마는 바꾸지 않았다. 모델 설정 함수와 이름 사전 함수는 본문을 그대로 이동했으며, 다른 실행 함수는 삭제하지 않았다.

## 실행 방법

저장소 루트에서 실행한다. `python src/...py`, `python eval/...py` 등 직접 파일 실행 대신 모듈 명령을 사용한다. 패키지를 별도로 설치하거나 PYTHONPATH를 설정할 필요는 없다.

```bash
python -m src.preprocess.run data/generated/V072.md --out out
python -m src.pipeline data/generated/V072.md --out out
python -m src.chatbot.agent --list
python -m src.chatbot.agent --check-readme
python -m eval.recommend
python -m eval.recommend_rules
python -m eval.questions --set dev
python -m eval.compare --sets dev dev2 val
python -m eval.judge --help
python -m eval.pipeline --help
python -m generator.generate --help
python -m generator.check data/template/profiles data/template/gold_normalize.jsonl
python -m unittest discover -s tests
```

서버 진입점은 기존대로다.

```bash
python -m uvicorn main:app --host 0.0.0.0 --port 8000
```

Dockerfile도 기존 `COPY main.py`, `COPY src`, `COPY config`와 위 uvicorn 명령을 유지한다. 새 패키지 파일은 `COPY src`에 포함된다. 의존성 추가나 운영 배포는 하지 않았다.

## 변경 후 검증

- 전체 단위 테스트: **로컬 Python 3.11과 Docker Python 3.12에서 각각 329개 실행 성공, 기존 1개 건너뜀**. 기존 324개에 패키지 회귀 테스트 5개 추가. 컨테이너에서는 테스트 자료를 읽기 전용으로 제공하고 네트워크를 끈 상태로 실행했다.
- 새로운 Python 프로세스에서 src/eval/generator의 모듈 30개를 서로 다른 순서 3가지로 불러와도 정상이다. import 전후 검색 경로가 같으며 운영 모듈이 짧은 별도 이름으로 중복 로드되지 않는다.
- 관련 없는 `judge`, `parser`, `preprocess`, `pipeline`, `query`, `agent` 모듈이 먼저 있어도 올바른 패키지를 불러온다. 실제 판정 모듈과 pipeline의 judge 노드도 구분된다.
- 이름 충돌 상태에서도 표준 캐시와 실제 판정 재사용 캐시는 비워지고, 관련 없는 모듈의 값은 유지된다. 기존 표준 갱신·동시 요청 테스트도 통과한다.
- 정적 import 그래프에서 src 내부 순환 의존은 0개다. 수동 검색 경로 변경과 짧은 내부 모듈 import를 검사하는 테스트도 통과한다.
- 모듈 CLI 13개에서 `--help`, agent의 `--list`·기존 도구 단독 실행을 확인했다. 외부 모델을 부르는 프로필 신규 생성·전체 정규화 실행은 하지 않았다.
- V072 파싱·전처리 JSON이 변경 전과 동일하다.
- 개발용 추천 20개 사례의 전체 후보 점수·축·순위·민감도·단순 기준 비교와 대조 집계가 변경 전과 동일하다. 실행 소스 해시 등 재현 메타데이터는 import 파일 변경에 따라 달라져 비교에서 제외했다.
- 로컬 uvicorn을 실제 실행해 health·표준/모델 버전·OpenAPI·잘못된 chat/normalize 입력 응답이 변경 전과 같은지 확인했다. 실제 실행 환경과 동일하게 main/src/config만 있는 임시 폴더에서 검증했다.
- 실제 Dockerfile로 로컬 이미지를 빌드하고 기본 CMD로 컨테이너를 실행했다. **Python 3.12** 컨테이너 안에서 health·버전·OpenAPI·잘못된 chat 입력의 HTTP 응답을 확인한 뒤 임시 컨테이너를 종료했다.

회귀 결과는 네트워크 없는 단위 테스트·고정된 개발용 입력·로컬/컨테이너 HTTP 검사에 대한 것이다. 외부 LLM/Jev/BE 서비스와의 실시간 통합이나 운영 배포를 검증한 것으로 해석하지 않는다.
