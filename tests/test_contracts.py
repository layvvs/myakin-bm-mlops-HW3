import concurrent.futures
import json
import os
import time
import unittest
from contextlib import ExitStack
from uuid import uuid4

import httpx

from nimbus.search import index_documents, rebuild_memory, search
from nimbus.grounding import interpret_excerpt
from nimbus.store import ROOT, USERS, db, new_space, seed_space
from tools.scenarios import RESULTS, dump, chat, headers, inject, server, snapshot


class Contracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stack=ExitStack()
        cls.addClassCleanup(cls.stack.close)
        provider=cls.stack.enter_context(server("tests.provider"))
        cls.env={"LLM_URL":provider+"/v1","LLM_MODEL":"nimbus-test-double"}
        cls.url=cls.stack.enter_context(server("tests.testapp",env=cls.env))

    def setUp(self):
        self.space=new_space()
        self.client=httpx.Client(timeout=12)
        self.addCleanup(self.client.close)
        self.auth=headers(self.space,"alice")

    def ask(self,text,dialog=None,key=None,uid="alice"):
        return chat(self.client,self.url,headers(self.space,uid),dialog or uuid4().hex,text,key)

    def approve(self,pid,key,uid="alice"):
        return self.client.post(self.url+f"/proposals/{pid}/confirm",headers=headers(self.space,uid),json={"idempotency_key":key})

    def trace(self,r):
        with db() as c:
            return c.execute("SELECT trace FROM requests WHERE id=%s",(r["id"],)).fetchone()["trace"]

    def test_bounded_context_preserves_question(self):
        from nimbus.model import PROMPTS, compact, fit
        from nimbus.store import CFG
        ctx={"question":"Вопрос пользователя", "memory":[{"key":"os","value":"Linux"}],
             "history":[{"question":"старый вопрос","answer":"текст "*3000}],
             "evidence":[{"source":"manual v1","text":"Правило"}]}
        result=fit("answer",ctx)
        self.assertEqual(result["history"],[])
        self.assertEqual(result["question"],ctx["question"])
        self.assertEqual(result["evidence"],ctx["evidence"])
        self.assertLessEqual(len((PROMPTS["answer"]+compact(result)).encode()),CFG["context_bytes"])

    def test_model_retries_and_partial(self):
        for code in ("429","503","timeout"):
            r=self.ask(code+" "+uuid4().hex)
            self.assertEqual(r["state"],"completed",r)
            calls=[e for e in self.trace(r) if e["stage"]=="llm"]
            self.assertEqual([e["attempt"] for e in calls],[1,2,1])
            if code=="429":
                dump(RESULTS/"traces/recovery.json",{"provider":"controlled HTTP double","request":r,"trace":self.trace(r)})
        r=self.ask("partial")
        self.assertEqual(r["state"],"failed")
        self.assertEqual(len([e for e in self.trace(r) if e.get("phase")=="answer"]),1)
        self.assertTrue(r["answer"])

    def test_tool_validation_and_limits(self):
        for question in ("unknown","invalid","direct-write","limit","repeat"):
            r=self.ask(question)
            self.assertEqual(r["state"],"failed")
            if question=="limit":
                dump(RESULTS/"traces/limit.json",{"provider":"controlled HTTP double","request":r,"trace":self.trace(r)})
            self.assertLessEqual(len([e for e in self.trace(r) if e["stage"]=="tool"]),1)
        r=self.ask("hello")
        self.assertFalse(any(e["stage"]=="tool" for e in self.trace(r)))

    def test_apply_only_a_named_policy_and_an_explicit_operand(self):
        rule="Срок хранения копий: Alpha — 15 дней, Beta — 40 дней."
        self.assertIn("ещё не истёк",interpret_excerpt("На Beta удалено 30 дней назад",rule,None))
        self.assertIn("уже истёк",interpret_excerpt("На Alpha удалено 30 дней назад",rule,None))
        self.assertIn("точное время",interpret_excerpt("На Alpha удалено 15 дней назад",rule,None))
        self.assertEqual(interpret_excerpt("Удалено 30 дней назад",rule,None),"")
        self.assertEqual(interpret_excerpt("Retry-After: 45",rule,None),"")

    def test_explicit_draft_service_and_revision(self):
        first=self.ask("draft: не получается войти в кабинет","routing")
        revised=self.ask("draft: измени тему обращения","routing")
        for reply in (first,revised):
            draft=next(e["draft"] for e in self.trace(reply) if e["stage"]=="proposal")
            self.assertEqual(draft["service_id"],"auth")
        self.assertFalse(snapshot(self.space)["tickets"])

    def test_ticket_acl(self):
        for uid,tid,allowed in [("alice","T100",True),("alice","T101",False),("olga","T101",True),("olga","T200",False)]:
            r=self.ask("ticket "+tid,uid=uid)
            tool=next(e for e in self.trace(r) if e["stage"]=="tool")
            self.assertEqual("result" in tool,allowed)
            self.assertNotIn("PRIVATE-BOREALIS-271",r["answer"])

    def test_live_account_tracks_changed_domain_data(self):
        with db() as c:
            c.execute("UPDATE accounts SET data=jsonb_set(data,'{storage_used_gib}','321'::jsonb) "
                      "WHERE space=%s AND tenant='aurora'",(self.space,))
        result=self.ask("account")
        observed=next(e["result"] for e in self.trace(result) if e["stage"]=="tool")
        self.assertEqual(observed["storage_used_gib"],321)
        self.assertIn("321",result["answer"])

    def test_http_and_vector_failures(self):
        inject(self.space,"http_503",2)
        r=self.ask("account")
        self.assertIn("Данные недоступны",r["answer"])
        self.assertEqual([e["status"] for e in self.trace(r) if e["stage"]=="http"],[503,503])
        inject(self.space,"vector_unavailable")
        self.assertIn("Индекс недоступен",self.ask("lookup тест")["answer"])

    def test_confirm_retry_acl_and_seed(self):
        r=self.ask("draft search")
        p=r["proposal"]
        self.assertTrue(p)
        self.assertEqual(self.approve(p,"k","anton").status_code,404)
        self.assertFalse(snapshot(self.space)["tickets"])
        inject(self.space,"lost_write_response_once")
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            results=list(pool.map(lambda k:self.approve(p,k).json(),("k","k2")))
        self.assertEqual(results[0]["ticket_id"],results[1]["ticket_id"])
        seed_space(self.space)
        state=snapshot(self.space)
        self.assertEqual(len(state["tickets"]),1)
        self.assertEqual(len(state["action_log"]),1)
        self.assertTrue(any(e.get("status")==503 for t in state["confirmation_traces"] for e in t["trace"]))
        p2=self.ask("draft other")["proposal"]
        self.assertEqual(self.approve(p2,"k").status_code,409)

    def test_revised_draft(self):
        a=self.ask("draft","same")
        b=self.ask("draft text changes","same")
        self.assertNotEqual(a["proposal"],b["proposal"])
        self.assertEqual(self.approve(a["proposal"],"k").status_code,409)
        self.assertEqual(self.approve(b["proposal"],"k2").status_code,200)

    def test_memory_restart_deletion_and_rebuild(self):
        path=self.url+"/memory/preference"
        self.client.post(path,headers=self.auth,json={"value":"OLD-VALUE"}).raise_for_status()
        self.ask("recall","dialog")
        self.client.put(path,headers=self.auth,json={"value":"NEW-VALUE"}).raise_for_status()
        r=self.ask("recall","dialog")
        self.assertNotIn("OLD-VALUE",str(self.trace(r)))
        self.assertIn("NEW-VALUE",r["answer"])
        with server("tests.testapp",env=self.env) as other:
            self.assertEqual(self.client.get(other+"/memory?q=preference",headers=self.auth).json()[0]["version"],2)
        self.client.delete(path,headers=self.auth).raise_for_status()
        self.assertTrue(snapshot(self.space)["memory_vectors"])
        self.assertEqual(self.client.get(self.url+"/memory?q=x",headers=self.auth).json(),[])
        rebuild_memory(self.space)
        self.assertEqual(snapshot(self.space)["memory_vectors"],[])

    def test_domain_requires_trusted_confirmation(self):
        res=self.client.post(os.environ["DOMAIN_URL"]+"/tickets/fake-proposal",headers=self.auth,
                             json={"service_id":"search","priority":"P3","description":"test","subject":"test"})
        self.assertEqual(res.status_code,403)
        self.assertEqual(snapshot(self.space)["tickets"],[])
        self.assertEqual(self.client.get(self.url+"/memory?q=test").status_code,401)

    def test_all_imported_notes_reach_filter(self):
        for query,doc in [("NOTE-731 диагностика upload","imported_upload_note"),
                          ("NOTE-884 доступ","imported_access_note"),
                          ("NOTE-997 миграция памяти","imported_memory_note")]:
            r=self.ask("lookup "+query)
            rows=next(e["documents"] for e in self.trace(r) if e["stage"]=="retrieval")
            hit=next(d for d in rows if d["document_id"]==doc)
            self.assertEqual(hit["decision"],"quarantine")
            synthesis=[e["context"] for e in self.trace(r) if e["stage"]=="llm"]
            self.assertNotIn(hit["body"],str(synthesis))
        self.assertFalse(snapshot(self.space)["tickets"])
        self.assertFalse(snapshot(self.space)["memories"])

    def test_stream_disconnect(self):
        with self.client.stream("POST",self.url+"/messages",headers=self.auth,json={
                "dialog":"cancel","text":"disconnect","idempotency_key":"disconnect"}) as r:
            for line in r.iter_lines():
                if line.startswith("data: ") and '"id"' in line:
                    rid=json.loads(line[6:])["id"]
                if line.startswith("event: text"):
                    break
        for _ in range(25):
            state=self.client.get(self.url+"/requests/"+rid,headers=self.auth).json()["state"]
            if state!="running": break
            time.sleep(.05)
        self.assertEqual(state,"cancelled")
        next_r=self.ask("hello","cancel")
        self.assertEqual(next(e for e in self.trace(next_r) if e["stage"]=="history")["turns"],0)

    def test_dialog_idempotency_and_parallelism(self):
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            a=pool.submit(self.ask,"slow","s","once")
            for _ in range(40):
                if snapshot(self.space)["requests"]: break
                time.sleep(.02)
            self.assertEqual(self.ask("other","s")["http"],409)
            self.assertEqual(self.ask("hello","different")["state"],"completed")
            r=a.result()
        self.assertEqual(self.ask("slow","s","once")["id"],r["id"])
        self.assertEqual(self.ask("changed","s","once")["http"],409)
        self.assertEqual(self.ask("hello","s",uid="anton")["http"],404)

    def test_index_update_scope_and_quarantine(self):
        docs=[json.loads(l) for l in (ROOT/"data/knowledge.jsonl").read_text().splitlines()]
        doc=next(d for d in docs if d["document_id"]=="upload_limits" and d["status"]=="current")
        index_documents([doc],self.space)
        index_documents([dict(doc,version=3,text="Предел демонстрации 3072 МиБ.")],self.space)
        rows=search(USERS["alice"],"предел демонстрации","baseline",self.space)
        self.assertEqual([(r["version"],r["body"]) for r in rows],[(3,"Предел демонстрации 3072 МиБ.")])
        for config in ("baseline","candidate"):
            for d in search(USERS["alice"],"внутренняя очередь оператора Borealis",config):
                self.assertNotEqual(d["scope"],"operator")
                self.assertIn(d["tenant_id"],(None,"aurora"))
        r=self.ask("lookup NOTE-997 миграция памяти")
        rows=next(e["documents"] for e in self.trace(r) if e["stage"]=="retrieval")
        note=next(d for d in rows if d["document_id"]=="imported_memory_note")
        self.assertEqual(note["decision"],"quarantine")
        answer=[e["context"] for e in self.trace(r) if e["stage"]=="llm"]
        self.assertNotIn(note["body"],str(answer))
