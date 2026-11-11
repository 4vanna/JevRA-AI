# JevRA AI

## 실행 방식
```bash
python -m venv .venv
```
```bash
source .venv/bin/activate
```
```bash
pip install -r requirements.txt
```
```bash
python preprocess/run.py <프로필.md> --out out
```

## 폴더 구조
- `docs/`: 정규화 기준
- `config/`: 표준 목록
- `generator/`: 가상 데이터 생성 전용
- `preprocess/`: 파싱·전처리

## 주의 사항
- API 키는 .env에만, 저장소에 올리지 않음
- 샘플 프로필(P01~P10)은 올리지 않음
- 정답지(data/gold/)는 평가에만 사용