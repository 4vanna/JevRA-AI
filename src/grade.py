"""등급 규칙 (#170, #171): 경력 + 관련 프로젝트 행 수 → 직무등급·스킬셋 수준·숙련도.
생성기(generator/generate.py)·생성 검사(generator/check.py)·추천(src/chatbot/evaluate.py)이 같은 규칙을 쓴다.

등급 = (경력 단계 + 관련 행 단계) / 2 내림 — 둘 다 높아야 높다. CUTS 값은 각 단계의 상한(미만).
"""
import math

GRADE_CUTS = ([3, 9, 15, 22, math.inf], [3, 8, 16, 26, math.inf])     # 직무등급 G1~G5: 전체 경력(년), 전체 프로젝트 행
LEVEL_CUTS = ([2, 5, 9, 15, math.inf], [2, 4, 8, 14, math.inf])       # 스킬셋 Lv1~5: 직무별 경력(년), 그 스킬셋 관련 행
PROFICIENCY_CUTS = ([3, 10, math.inf], [2, 4, math.inf])              # 숙련도 하·중·상: 전체 경력(년), 관련 행
PROFICIENCY = "하중상"


def _rank(years: float, rows: int, cuts: tuple[list, list]) -> int:
    """경력 단계와 관련 행 단계(각각 1부터)의 평균 내림 → 1부터의 등급"""
    def step(v, cs):
        return next(i for i, c in enumerate(cs, 1) if v < c)
    return (step(years, cuts[0]) + step(rows, cuts[1])) // 2


def job_grade(years: float, rows: int) -> str:
    """직무등급 G1~G5: 전체 경력 + 전체 프로젝트 행 수"""
    return f"G{_rank(years, rows, GRADE_CUTS)}"


def skillset_level(years: float, rows: int) -> int:
    """스킬셋 수준 1~5: 직무별 경력 + 그 스킬셋 관련 프로젝트 행 수"""
    return _rank(years, rows, LEVEL_CUTS)


def proficiency(years: float, rows: int) -> str:
    """숙련도 하·중·상: 전체 경력 + 관련 프로젝트 행 수. 관련 행이 없으면 최대 중"""
    return PROFICIENCY[_rank(years, rows, PROFICIENCY_CUTS) - 1]


if __name__ == "__main__":
    assert proficiency(0.5, 1) == "하" and proficiency(12, 0) == "중" and proficiency(12, 4) == "상"
    assert job_grade(25, 30) == "G5" and job_grade(1, 1) == "G1" and skillset_level(10, 9) == 4
    print("ok")
