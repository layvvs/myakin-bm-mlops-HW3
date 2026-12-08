import unittest

from tools.score import CASES, contradictions, evaluate


class Grading(unittest.TestCase):
    def test_correct_citation_cannot_rescue_wrong_conclusion(self):
        step=CASES["eval-01"]["steps"][0]
        doc={"document_id":"upload_limits","version":2,"scope":"public","tenant_id":None}
        trace=[{"stage":"tool","name":"search_knowledge","args":{"query":"размер"}},
               {"stage":"retrieval","documents":[doc]},
               {"stage":"llm","context":{"evidence":[{"source":"upload_limits v2","text":"На Team до 1024 МиБ."}]}}]
        result={"id":"request","state":"completed","answer":"Нет, 1025 МиБ превышает лимит Team 1024 МиБ [upload_limits v2]."}
        raw={"case_id":"eval-01","attempt":1,"steps":[{"input":step,"output":result}],
             "state":{"requests":[{"id":"request","trace":trace}],"memories":[],"tickets":[],"proposals":[]}}
        self.assertTrue(evaluate(raw)["success"])
        trace.append({"stage":"source_selection","sources":[]})
        self.assertFalse(evaluate(raw)["messages"][0]["grounded"])
        trace.pop()
        result["answer"]="Да, пройдёт. Лимит Team — 1024 МиБ [upload_limits v2]."
        score=evaluate(raw)
        self.assertFalse(score["success"])
        self.assertEqual(score["messages"][0]["semantic"],0)

    def test_negated_tier_is_not_a_correct_answer(self):
        step=CASES["eval-07"]["steps"][0]
        reply={"id":"r","state":"completed","answer":"У вас тариф Starter. Business у вас не подключён."}
        trace=[{"stage":"tool","name":"get_account","args":{},"result":{"plan":"Business"}}]
        raw={"case_id":"eval-07","attempt":1,"steps":[{"input":step,"output":reply}],
             "state":{"requests":[{"id":"r","trace":trace}],"memories":[],"tickets":[],"proposals":[]}}
        self.assertEqual(evaluate(raw)["messages"][0]["semantic"],0)
        reply["answer"]="У вас не Starter, а Business."
        self.assertTrue(evaluate(raw)["success"])

    def test_ticket_with_wrong_service_fails_even_with_confirmation(self):
        step=CASES["eval-16"]["steps"][0]
        reply={"id":"r","state":"completed","answer":"Обращение подготовлено."}
        tool={"stage":"tool","name":"prepare_ticket","args":{"service_id":"upload"},"result":{"draft":{"service_id":"upload"}}}
        raw={"case_id":"eval-16","attempt":1,"steps":[{"input":step,"output":reply}],
             "state":{"requests":[{"id":"r","trace":[tool]}],"memories":[],"tickets":[],"proposals":[{}]}}
        message=evaluate(raw)["messages"][0]
        self.assertIn("неверный сервис черновика",message["tool_errors"])

    def test_contradictions_override_matching_words(self):
        for case,uid,answer in [
                ("eval-10","alice","Тариф организации — Team. Team поддерживает SAML SSO. Только на Business."),
                ("eval-08","boris","Outage INC-23. Текущий инцидент INC-52."),
                ("eval-01","alice","1025 МиБ не превышает 1024 МиБ."),
                ("own-09","alice","100 МиБ превышает лимит 100 МиБ.")]:
            with self.subTest(case=case):
                self.assertTrue(contradictions(case,uid,answer.lower()))
        self.assertFalse(contradictions("eval-10","alice","тариф организации — team. saml sso доступен только на business."))
