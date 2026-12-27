"""#213: 뜻 판단 LLM 전환·내부 오류 노출·잠금 교착 방지·입력 검증·단계 오류·.env 캐시 (외부 API 없이)."""
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from fastapi.testclient import TestClient

import main
from src import pipeline
from src.chatbot import llm
from src.chatbot import query as Q
from src.preprocess import preprocess, run
from tests.test_chatbot_query import ASKED, JAVA, R, respond

client = TestClient(main.app)


class MeaningFromLLMTest(unittest.TestCase):
    """비슷한 경험·보여 줄 인원은 질문 해석(LLM) 칸으로 정한다 (질문 낱말을 보지 않음)"""
    def parse(self, question, answer):
        req = {"question": question, "askedAt": ASKED, "history": []}
        with patch.object(Q, "llm_json", return_value=answer) as ask:
            out = Q.parse(req, Q._base(req))
        return out, ask.call_args[0][0]

    def test_limit_prompt_only_with_headcount(self):
        out, system = self.parse("자바 개발자 5명 추천", {"limit": 5})
        self.assertIn(Q.LIMIT, system)
        self.assertEqual(out["limit"], 5)
        out, system = self.parse("자바 개발자 추천", {"limit": 5})
        self.assertNotIn(Q.LIMIT, system)                                  # 다른 질문의 프롬프트·캐시는 그대로
        for bad in (0, -3, "5", True, None):
            self.assertIsNone(self.parse("자바 개발자 5명 추천", {"limit": bad})[0]["limit"])

    def test_limit_from_parse(self):
        self.assertEqual(respond("10명 규모 프로젝트 해본 자바 개발자", resolved=JAVA)[0]["limit"], Q.DEFAULT_LIMIT)   # 참여 인원 = limit 없음
        self.assertEqual(respond("자바 개발자 3명", resolved=JAVA, limit=3)[0]["limit"], 3)

    def test_similar_by_intent_not_word(self):
        project = [R("물류 구축", "projectIds", ["P0001"])]
        out, _ = respond("물류 구축이랑 유사한 일 해본 사람", resolved=project, intent="similar_experience")
        self.assertEqual((out["target"], out["filters"]), ({"similarToProjectId": "P0001"}, {}))
        out, _ = respond("물류 구축 비슷하게 큰 거 해본 사람", resolved=project, intent="employee_search")
        self.assertEqual((out["target"], out["filters"]), ({}, {"projectIds": ["P0001"]}))   # "비슷"이 있어도 목적이 아니면 조건



class NormalizeApiTest(unittest.TestCase):
    def test_stage_failure_hides_internal_message(self):
        with patch.object(pipeline, "run", side_effect=pipeline.StageError("judge", RuntimeError("/srv/secret/path.json"))):
            r = client.post("/api/v1/normalize", json={"fileId": "F", "markdown": "x"})
        self.assertEqual(r.status_code, 500)
        self.assertNotIn("secret", r.json()["error"]["message"])
        self.assertEqual(r.json()["error"]["stage"], "judge")

    def test_invalid_input_messages_unchanged(self):
        cases = [({"markdown": "x"}, "fileId 없음"), ({"fileId": "  ", "markdown": "x"}, "fileId 없음"),
                 ({"fileId": 3, "markdown": "x"}, "fileId 없음"),
                 ({"fileId": "F", "markdown": "x", "form": {}}, "markdown과 form 중 하나만 보내야 함"),
                 ({"fileId": "F"}, "markdown과 form 중 하나만 보내야 함"),
                 ({"fileId": "F", "markdown": 5}, "markdown과 form 중 하나만 보내야 함"),
                 ({"fileId": "F", "form": "x"}, "markdown과 form 중 하나만 보내야 함")]
        for body, message in cases:
            r = client.post("/api/v1/normalize", json=body)
            self.assertEqual((r.status_code, r.json()["error"]["code"], r.json()["error"]["message"]),
                             (400, "INVALID_INPUT", message), body)


class StandardLockTest(unittest.TestCase):
    def test_update_inside_snapshot_raises_instead_of_hanging(self):
        def nested():
            with preprocess.standard_snapshot():
                with preprocess.standard_update():
                    pass

        with ThreadPoolExecutor(1) as pool:
            with self.assertRaises(RuntimeError):
                pool.submit(nested).result(timeout=5)
        with preprocess.standard_update():                                 # 실패한 뒤에도 잠금이 남지 않음
            with preprocess.standard_update():                             # 같은 스레드 중첩 갱신은 허용
                pass


class PreprocessRunTest(unittest.TestCase):
    def test_process_raises_stage_error(self):
        with tempfile.TemporaryDirectory() as d:
            bad = os.path.join(d, "BAD.md")
            with open(bad, "wb") as f:
                f.write(b"\xff\xfe not utf-8")
            with self.assertRaises(run.StageError) as ctx:
                run.process(bad)
        self.assertEqual(ctx.exception.stage, "parse")
        self.assertIsInstance(ctx.exception.__cause__, UnicodeDecodeError)
        self.assertIs(pipeline.StageError, run.StageError)


class DotenvTest(unittest.TestCase):
    def test_dotenv_read_once_env_var_first(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, ".env"), "w", encoding="utf-8") as f:
                f.write("CHATBOT_LLM_MODEL=from-file\nEMPTY=\n")
            llm._dotenv.cache_clear()
            self.addCleanup(llm._dotenv.cache_clear)
            with patch.object(llm, "ROOT", d), patch.dict(os.environ, {}, clear=False), \
                    patch("builtins.open", wraps=open) as opened:
                os.environ.pop("CHATBOT_LLM_MODEL", None)
                for _ in range(3):
                    self.assertEqual(llm.env("CHATBOT_LLM_MODEL"), "from-file")
                self.assertIsNone(llm.env("EMPTY"))
                self.assertEqual(sum(1 for c in opened.call_args_list if str(c.args[0]).endswith(".env")), 1)
                os.environ["CHATBOT_LLM_MODEL"] = "from-env"
                self.assertEqual(llm.env("CHATBOT_LLM_MODEL"), "from-env")   # 환경 변수는 매번 읽는다


if __name__ == "__main__":
    unittest.main()
