"""클라이언트 경력 템플릿(`<!-- JevRA career template v1 -->`) 파싱·전처리 검사 (#160)

    python -m unittest tests/test_parse_template.py
"""
import os
import sys
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path[:0] = [os.path.join(ROOT, "src"), os.path.join(ROOT, "src", "preprocess")]
from parser import parse_markdown  # noqa: E402
from preprocess import preprocess_profile  # noqa: E402

TEMPLATE = """<!-- JevRA career template v1 -->
# JevRA 경력 템플릿
표의 열 이름과 섹션을 유지해 주세요. 행은 추가할 수 있습니다.

## 프로필 [profile]
| 전체 경력 | 근속연수 |
| --- | --- |
| 12.5년 | 8년 |

## 직무 및 스킬셋 [jobs]
| 직무 | 직무등급 | 스킬셋 | 스킬셋 수준 | 직무별 경력 | 스킬셋 부여일 | 설명 |
| --- | --- | --- | --- | --- | --- | --- |
| SW 개발 | 프로 | Back-end Dev. | Lv.3 | 5년 2개월 | 2024-01-31 | API 개발 |

## 핵심역량 [competencies]
| 핵심역량 |
| --- |
| 대용량 결제 시스템 설계 |

## 보유기술 [skills]
| 보유 기술 | 숙련도 |
| --- | --- |
| 자바 | 상 |
| springboot3.x | 중 |

## 프로젝트 수행이력 [projects]
| 프로젝트명 | 고객사 | 도메인 | 수행 역할 | 시작일 | 종료일 | 프로젝트 사용 기술 | 고객 커버 범위 | 주요성과 및 수행 내용 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 결제 플랫폼 고도화 | (주)SK텔레콤 | 통신 | 수행 PM / 인프라 PL | 2023-01-02 | 2023-12-31 | Kafka, 자바 | - | 정산 시간 40% 단축<br>장애 0건 |
|  |  |  |  |  |  |  |  |  |

## 발령 이력 [assignments]
| 팀 이름 | 발령 기간 | 시작일 | 종료일 | 수행 업무 및 조직 맥락 |
| --- | --- | --- | --- | --- |
| ai Lab1팀 | 3년 | 2020-08-23 | 현재 | 결제 개발 |

## 자격증 [certificates]
| 자격증명 | 발급기관 | 구분 | 취득일 |
| --- | --- | --- | --- |
| 정보처리기사 | 한국산업인력공단 | 국가 | 2015-05-20 |

## 전문가 활동 [activities]
| 활동명 | 구분 · 유형 | 활동 기간 | 활동 설명 |
| --- | --- | --- | --- |
| 사내 기술 세미나 | 사내 · 발표 | 2024-05~2024-06 | API 성능 개선 사례 공유 |
| 외부 강연 | 강의 | 2024-07 |  |

## 포상 [awards]
| 포상명 | 수여 주체 | 수상일 | 포상 사유 |
| --- | --- | --- | --- |
| 우수 프로젝트 팀 상 | 경영진 | 2024-02-10 | 결제 고도화 기여<br>운영 안정화 |
"""


class TemplateParseTest(unittest.TestCase):
    def setUp(self):
        self.p = parse_markdown(TEMPLATE, "V001")
        self.pre = preprocess_profile(self.p)

    def test_every_section_read(self):
        counts = {k: len(getattr(self.p, k)) for k in (
            "career_summary", "profile_jobs", "competencies", "formal_skills", "projects",
            "assignments", "certifications", "activities", "awards")}
        self.assertEqual(counts, {"career_summary": 1, "profile_jobs": 1, "competencies": 1, "formal_skills": 2,
                                  "projects": 1, "assignments": 1, "certifications": 1, "activities": 2, "awards": 1})
        self.assertIsNone(self.p.person_id)
        self.assertEqual(self.p.warnings, [])
        self.assertEqual(len(self.pre["source_rows"]), 7)

    def test_columns_reach_preprocess(self):
        pr = self.pre["project"][0]
        self.assertEqual(pr["project"]["clean"], "결제 플랫폼 고도화")
        self.assertEqual(pr["start_date"]["value"], "2023-01-02")
        self.assertTrue(pr["roles"] and pr["skills"] and pr["clients"])
        self.assertEqual(pr["achievement"], "정산 시간 40% 단축<br>장애 0건")
        a = self.pre["assignment"][0]
        self.assertEqual((a["team"]["raw"], a["is_current"]), ("ai Lab1팀", True))
        self.assertEqual(self.pre["profile_career"]["total_years"], 12.5)
        self.assertEqual(self.pre["profile_job"][0]["level"], 3)
        self.assertEqual(self.pre["certification"][0]["name"]["raw"], "정보처리기사")
        skill = self.pre["member_skill"][0]
        self.assertEqual((skill["category"], skill["skill"]["raw"], skill["proficiency"]), (None, "자바", "상"))
        self.assertEqual(self.pre["core_competency"][0]["sentence"], "대용량 결제 시스템 설계")

    def test_mentions_created(self):
        types = {m["type"] for m in self.pre["mentions"]}
        self.assertTrue({"PROJECT", "CLIENT", "ROLE", "SKILL", "DOMAIN", "TEAM", "JOB", "JOB_GRADE", "SKILLSET",
                         "MEMBER_SKILL", "CERT_NAME"} <= types)

    def test_activity_and_award(self):
        act, act2 = self.pre["expert_activity"]
        self.assertEqual((act["scope"], act["activity_type"], act["start_date"]["value"], act["end_date"]["value"]),
                         ("사내", "발표", "2024-05-01", "2024-06-01"))
        self.assertEqual((act2["scope"], act2["activity_type"], act2["description"]), (None, "강의", None))
        award = self.pre["award"][0]
        self.assertEqual((award["title"], award["award_date"]["value"], award["awarded_by"], award["reason"], award["errors"]),
                         ("우수 프로젝트 팀 상", "2024-02-10", "경영진", "결제 고도화 기여\n운영 안정화", []))


if __name__ == "__main__":
    unittest.main()
