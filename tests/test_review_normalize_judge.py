"""JEV-273: 코드 리뷰에서 나온 정규화 판정 문제 (#190). 네트워크 없음

    python -m unittest tests/test_review_normalize_judge.py
"""
import collections
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src", "preprocess"))
sys.path.insert(0, os.path.join(ROOT, "src", "normalize"))
import alias  # noqa: E402
import candidates  # noqa: E402
import decide  # noqa: E402
import judge  # noqa: E402
from test_judge_client import NO_RULE, Base, answer, mention, ok  # noqa: E402


def result(by, decision="C05", **extra):
    return {"mention_id": "V001:1:client:0", "type": "CLIENT", "decision": decision, "by": by, "confidence": 0.95,
            "probabilities": {}, "reason": "x", **extra}


class ConflictKeepsAliasTest(unittest.TestCase):
    """1. 고객사·연도 충돌 검사는 모델 답만 HR로 돌린다 (HR 확정 별칭은 그대로)"""
    CLIENT = {"mention_id": "V001:1:client:0", "type": "CLIENT", "context": {"project": "SK 차세대"}}
    PROJECT = {"mention_id": "V001:1:client:0", "type": "PROJECT", "attrs": {"year": "2019"}, "context": {}}

    CASES = (("alias", "hr", False), ("alias", "jev", True), ("jev", None, True))   # (by, source, HR로 돌림) 모델 별칭은 검사 (#198)

    def test_client_conflict(self):
        for by, source, hr in self.CASES:
            with self.subTest(by=by, source=source), mock.patch.object(judge, "clients_in_name", return_value={"C02"}):
                rs = [result(by, source=source)]
                expected = "HR_REVIEW:UNDECIDABLE" if hr else "C05"
                judge._client_conflict(rs, [self.CLIENT])
                self.assertEqual(rs[0]["decision"], expected)

    def test_year_conflict(self):
        for by, source, hr in self.CASES:
            with self.subTest(by=by, source=source), mock.patch.object(judge, "year_conflict", return_value=True):
                rs = [result(by, "P0001", type="PROJECT", source=source)]
                expected = "HR_REVIEW:UNDECIDABLE" if hr else "P0001"
                judge._year_conflict(rs, [self.PROJECT])
                self.assertEqual(rs[0]["decision"], expected)


class AliasThresholdTest(unittest.TestCase):
    """2. 별칭 분기는 저장한 모델의 기준값으로, HR 확정 별칭은 항상 AUTO"""
    @staticmethod
    def auto(model, kind=None):
        return {"jev": 0.7, "fallback": 0.6}.get(model)          # 기본 모델·hr 등 모르는 값은 기본 모델 기준이 아님을 보려고 None

    def test_fallback_model_alias_uses_its_threshold(self):
        r = result("alias", type="ROLE", confidence=0.65, source="fallback")
        with mock.patch.object(judge, "auto_threshold", self.auto):
            self.assertEqual(decide.route(r), "AUTO")

    def test_hr_alias_is_auto_even_without_default_threshold(self):
        r = result("alias", type="ROLE", confidence=1.0, source="hr")
        with mock.patch.object(judge, "auto_threshold", return_value=None):
            self.assertEqual(decide.route(r), "AUTO")

    def test_hr_alias_label_goes_to_hr(self):
        """BE 별칭은 HR_REVIEW 라벨도 source hr로 저장한다 → 라벨은 AUTO가 아니라 HR (#198)"""
        for label in decide.HR_LABELS:
            with self.subTest(label=label):
                r = result("alias", label, type="ROLE", confidence=1.0, source="hr")
                self.assertEqual(decide.route(r), "HR")

    def test_alias_result_keeps_source(self):
        e = {"decision": "R01", "confidence": 0.9, "source": "jev", "decided_at": "2026-12-10T00:00:00"}
        self.assertEqual(judge._from_alias(mention(), e)["source"], "jev")


class AllowedBeforeCutTest(unittest.TestCase):
    """3. 같은 고객사 후보는 상위 n*20개로 자르기 전에 거른다"""
    def test_low_ranked_allowed_candidate_survives(self):
        idx = candidates.Index.__new__(candidates.Index)
        idx.kind, idx.exact = "PROJECT", collections.defaultdict(set)
        idx.grams, idx.keys = collections.defaultdict(set), collections.defaultdict(set)
        items = {f"P{i:04d}": "시스템구축" for i in range(300)} | {"P9999": "물류시스템"}
        for cid, k in items.items():
            idx.keys[cid].add(k)
            for g in candidates.bigrams(k):
                idx.grams[g].add(cid)
        hits = idx.search("물류시스템구축", allowed={"P9999"})
        self.assertEqual([c for c, _ in hits], ["P9999"])


class ReuseScopeTest(Base):
    """4. 재사용 답은 memo(실행 한 번) 안에서만 나누고, 별칭으로 다시 저장하지 않는다"""
    def setUp(self):
        super().setUp()
        p = mock.patch.object(judge, "REUSE", True)
        p.start()
        self.addCleanup(p.stop)

    def run_rows(self, memos, use_alias=False, conf=0.95):
        with mock.patch.object(judge, "resolve", return_value=NO_RULE), \
             mock.patch("urllib.request.urlopen", return_value=ok(answer("R01", conf))) as urlopen:
            out = [judge.judge_row([mention(start=f"202{i}-01", mid=f"V00{i}:1:x:0")], use_alias=use_alias, memo=m)[0][0]
                   for i, m in enumerate(memos)]
        return out, urlopen.call_count

    def test_separate_memos_do_not_share(self):
        _, calls = self.run_rows([{}, {}])
        self.assertEqual(calls, 2)

    def test_same_memo_reuses(self):
        memo = {}
        out, calls = self.run_rows([memo, memo])
        self.assertEqual((calls, out[1].get("reused")), (1, True))

    def test_low_confidence_not_reused(self):
        """기준값 미만 답은 퍼뜨리지 않는다: 같은 표기도 행마다 다시 판정 (첫 답 하나가 표기 전체를 HR로 보내지 않게)"""
        memo = {}
        out, calls = self.run_rows([memo, memo], conf=0.6)
        self.assertEqual((calls, out[1].get("reused"), memo), (2, None, {}))

    def test_reused_answer_not_saved_again(self):
        memo = {}
        with mock.patch.object(alias, "save", wraps=alias.save) as save:
            self.run_rows([memo, memo, memo], use_alias=True)
        self.assertEqual(save.call_count, 1)


if __name__ == "__main__":
    unittest.main()
