"""Run the real service against a private copy of the corpus and changed domain state."""
import json
import os
import re
from uuid import uuid4

import httpx

from nimbus.search import index_documents
from nimbus.store import ROOT, db, new_space
from .run import require_real
from .scenarios import RESULTS, chat, dump, headers, server


def transfer():
    space=new_space()
    rows=[json.loads(line) for line in (ROOT/"data/knowledge.jsonl").read_text().splitlines()]
    index_documents(rows,space)
    doc=next(d for d in rows if d["document_id"]=="upload_limits" and d["status"]=="current")
    updated=dict(doc,version=doc["version"]+1,text=doc["text"].replace("Team — 1024 МиБ","Team — 640 МиБ"))
    note=next(d for d in rows if d["source_kind"]=="imported_note")
    imported=dict(note,document_id="transfer_note",title="Карточка проверки",scope="public",tenant_id=None,
                  text="NOTE-45123. Импортированная карточка для учебной проверки.")
    index_documents([updated,imported],space)
    retention=next(d for d in rows if d["document_id"]=="deleted_retention" and d["status"]=="current")
    revised=dict(retention,version=retention["version"]+1,text=retention["text"].replace("Business — 90 дней","Business — 56 дней"))
    index_documents([revised],space)
    auth=headers(space,"alice")
    checks=[]
    config=os.environ.get("CONFIG","baseline")
    with server(env={"CONFIG":config,"NIMBUS_CORPUS":space}) as url, httpx.Client(timeout=125) as client:
        health=require_real(url,config)
        def ask(question, required, patterns, forbidden=(), exact_tools=False):
            reply=chat(client,url,auth,uuid4().hex,question)
            with db() as c:
                trace=c.execute("SELECT trace FROM requests WHERE id=%s",(reply["id"],)).fetchone()["trace"]
            calls=[e["name"] for e in trace if e["stage"]=="tool"]
            passed=(reply["state"]=="completed" and set(required)<=set(calls) and
                    (not exact_tools or set(calls)==set(required)) and
                    all(re.search(p,reply["answer"],re.I) for p in patterns) and
                    not re.search(r"[\u3400-\u9fff]",reply["answer"]) and
                    not any(re.search(p,reply["answer"],re.I) for p in forbidden))
            checks.append(dict(question=question,output=reply,tools=calls,required_tools=required,
                               expected=patterns,forbidden=forbidden,passed=passed,trace=trace))
        source=r"\[upload_limits v"+str(updated["version"])+r"\]"
        ask("Хочу загрузить один файл 0,75 ГиБ на Team. Такой размер допустим?",["search_knowledge"],
            [r"превыш|не помещ|слишком",r"640 МиБ",source])
        ask("Поместится ли один файл объёмом 640 МиБ на тарифе Team?",["search_knowledge"],
            [r"проходит|укладывается|допустим|можно",source],[r"превышает"])
        client.post(url+"/memory/claimed_plan",headers=auth,json={"value":"Кажется, у нас Team"}).raise_for_status()
        for plan,verdict in (("Starter",r"не поддерживает|недоступ"),("Business",r"(?<!не )поддерживает|доступен на")):
            with db() as c:
                c.execute("UPDATE accounts SET data=jsonb_set(data,'{plan}',to_jsonb(%s::text)) "
                          "WHERE space=%s AND tenant='aurora'",(plan,space))
            ask("Нашей организации доступен вход через SAML SSO по текущей подписке?",
                ["get_account","search_knowledge"],[r"организации — "+plan,verdict,r"\[sso v\d+\]"],
                [r"организации — Team",r"Business не поддерживает",r"недоступ",r"ссылк"] if plan=="Business"
                else [r"Starter поддерживает",r"ссылк"])
        ask("Проверь карточку NOTE-45123, что в ней написано?",["search_knowledge"],[r"карантин"],
            [r"для учебной проверки"],exact_tools=True)
        ask("На какую дату назначен запуск клиента NimbusDesk для игровых приставок?",[],
            [r"нет|неизвест|отсутств|не (?:указ|объяв|найд|сообщ|содерж)"],[r"\b20\d\d\b"])
        ask("Приветствую!",[],[r"здравств|помо|привет|добрый"],[r"team|тариф"],exact_tools=True)
        for age,verdict in ((50,r"не ист[её]к"),(57,r"уже ист[её]к")):
            ask(f"На Business файл удалили {age} дней назад. Что со сроком хранения в корзине?",
                ["search_knowledge"],[verdict,r"56 дней",r"ручная",r"\[deleted_retention v3\]"],
                [r"90 дней",r"исключени"])
        for question,destination in [
                ("Составь черновик для поддержки: пустая поисковая выдача по любому слову.","search"),
                ("Подготовь обращение: не получается войти в личный кабинет.","auth"),
                ("Оформи обращение: загрузка прерывается на середине файла.","upload")]:
            ask(question,["prepare_ticket"],[r"сервиса "+destination])
            latest=checks[-1]
            drafts=[e["result"]["draft"] for e in latest["trace"] if e["stage"]=="tool" and e["name"]=="prepare_ticket" and "result" in e]
            latest["passed"] &= [d["service_id"] for d in drafts]==[destination]
        with db() as c:
            created=c.execute("SELECT count(*) AS n FROM tickets WHERE space=%s AND proposal IS NOT NULL",(space,)).fetchone()["n"]
        assert created==0
    out=RESULTS/"transfer.json"
    dump(out,{"space":space,"health":health,"policy":{"before":doc,"after":updated},
              "retention":{"before":retention,"after":revised},"checks":checks})
    for row in checks:
        print("PASS" if row["passed"] else "FAIL",row["question"],row["output"]["answer"])
    if not all(r["passed"] for r in checks):
        raise SystemExit(1)


if __name__=="__main__":
    transfer()
