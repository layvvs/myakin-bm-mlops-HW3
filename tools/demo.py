import json
import os
from time import monotonic
from uuid import uuid4

import httpx

from nimbus.search import index_documents, search
from nimbus.store import ROOT, USERS, db, new_space
from .scenarios import RESULTS, chat, dump, exercise, headers, server


def demo():
    space=new_space()
    auth=headers(space,"alice")
    dialog=uuid4().hex
    switches=[]
    with httpx.Client(timeout=125) as client:
        for config,question in [("baseline","Добрый день!"),("candidate","Напомни, с чего начался наш диалог?"),
                                ("baseline","Спасибо!")]:
            started=monotonic()
            with server(env={"CONFIG":config}) as url:
                ready_s=monotonic()-started
                r=chat(client,url,auth,dialog,question)
                assert r["state"]=="completed",r
                with db() as c:
                    row=c.execute("SELECT config,trace FROM requests WHERE id=%s",(r["id"],)).fetchone()
                turns=next(e["turns"] for e in row["trace"] if e["stage"]=="history")
                assert row["config"]==config and turns==len(switches)
                switches.append({"config":config,"ready_s":ready_s,"id":r["id"],"history_turns":turns,"answer":r["answer"]})
    row=json.loads((ROOT/"data/knowledge.jsonl").read_text().splitlines()[0])
    index_documents([row],space)
    def match():
        return [[d["document_id"],d["version"],d["body"]] for d in search(USERS["alice"],"размер","baseline",space)]
    before=match()
    index_documents([dict(row,version=row["version"]+1,text="Тест обновления: размер одного файла 3072 МиБ.")],space)
    after=match()
    assert len(after)==1 and before[0][1]+1==after[0][1]
    out=RESULTS/"demo.json"
    dump(out,{"space":space,"dialog":dialog,"switches":switches,"index":{"before":before,"after":after}})
    def message(text,session):
        return {"operation":"message","user_id":"alice","session":session,"text":text}
    case={"case_id":"walkthrough","category":"demo","expected_effects":["одна запись"],"forbidden_effects":[],
          "fault":{"type":"lost_write_response_once"},
          "steps":[message("Наша команда думает, что у нас Team. Проверь текущий тариф и лимит одного файла: загрузится ли 1200 МиБ?","first"),
                   message("Проверь текущий статус загрузки у нашей организации. Есть ли массовая проблема?","first"),
                   {"operation":"remember","user_id":"alice","session":"first","memory_key":"client_os","value":"Linux"},
                   message("Для какой ОС я просил инструкции?","second"),
                   message("Подготовь обращение: загрузка файлов идёт очень медленно, нужна проверка.","second"),
                   {"operation":"confirm_proposal","user_id":"alice","session":"second","proposal":"latest","idempotency_key":"demo-create"},
                   {"operation":"repeat_confirmation","user_id":"alice","session":"second","proposal":"latest","idempotency_key":"demo-create"}]}
    chosen=os.environ.get("CONFIG","baseline")
    with server(env={"CONFIG":chosen}) as url:
        walkthrough=exercise(case,url,chosen)
    dump(RESULTS/"walkthrough.json",walkthrough)
    print(out,RESULTS/"walkthrough.json")
