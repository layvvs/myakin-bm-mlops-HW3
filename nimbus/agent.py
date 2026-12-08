import asyncio
import os
from time import monotonic
from uuid import uuid4

import httpx
from fastapi import HTTPException
from psycopg.types.json import Jsonb

from .contracts import Account, Call, INPUTS, Plan, ServiceStatus, Ticket
from .grounding import NOTE, bind_plan, cited_answer, live_text
from .model import generate
from .search import INDEX, recall, search
from .store import CFG, db, fault


async def domain(user, method, path, result_type, trace, *, draft=None):
    headers={"Authorization":"Bearer "+user["token"]}
    if draft is not None:
        headers["X-Domain-Secret"]=os.environ["DOMAIN_SECRET"]
    for attempt in range(2):
        start=monotonic()
        try:
            async with httpx.AsyncClient(timeout=4) as client:
                r=await client.request(method,os.environ["DOMAIN_URL"]+path,headers=headers,json=draft)
                if fault(user["space"],"http_503"):
                    raise httpx.ReadError("simulated")
                r.raise_for_status()
                result=result_type.model_validate(r.json()).model_dump()
            trace.add("http",path=path,status=200,attempt=attempt+1,duration_s=monotonic()-start)
            return result
        except httpx.HTTPError as exc:
            code=exc.response.status_code if isinstance(exc,httpx.HTTPStatusError) else 503
            trace.add("http",path=path,status=code,attempt=attempt+1,duration_s=monotonic()-start)
            if code<500 or attempt:
                raise HTTPException(code,"Данные недоступны") from exc
            await asyncio.sleep(.08)


async def run(question, dialog, user, trace, rid):
    ident=(user["space"],user["user_id"],dialog)
    with db() as c:
        history=c.execute("SELECT question,answer FROM requests WHERE space=%s AND uid=%s AND dialog=%s "
                          "AND state='completed' AND started >= COALESCE((SELECT max(changed) FROM memories WHERE space=%s AND uid=%s),'-infinity') "
                          "ORDER BY started DESC LIMIT %s",(*ident,*ident[:2],CFG["history_turns"])).fetchall()[::-1]
    trace.add("history",turns=len(history))
    memory=recall(user,question)
    trace.add("memory",records=memory)
    context={"question":question,"history":history,"memory":memory}
    raw="".join([part async for part in generate("planner",{**context,"memory":[]},trace)])
    plan=Plan.model_validate_json(raw)
    intent,plan.calls=bind_plan(plan,question,history)
    trace.add("plan",intent=intent,calls=[c.model_dump() for c in plan.calls])
    # The effective region for live status comes from the authenticated account.
    names=[c.name for c in plan.calls]
    if "get_service_status" in names and "get_account" not in names[:names.index("get_service_status")]:
        plan.calls=[c for c in plan.calls if c.name!="get_account"]
        pos=next(i for i,c in enumerate(plan.calls) if c.name=="get_service_status")
        plan.calls.insert(pos,Call(name="get_account",args={}))
    if len(plan.calls)>CFG["max_tools"]:
        raise ValueError("tool_budget")
    used=set()
    evidence=[]
    proposal=None
    for call in plan.calls:
        start=monotonic()
        if call.name not in INPUTS:
            raise ValueError("unknown_tool")
        args=INPUTS[call.name].model_validate(call.args)
        signature=(call.name,args.model_dump_json())
        if signature in used:
            raise ValueError("repeated_tool")
        used.add(signature)
        event={"name":call.name,"args":args.model_dump()}
        try:
            if call.name=="search_knowledge":
                if fault(user["space"],"vector_unavailable"):
                    raise HTTPException(503,"Индекс недоступен")
                docs=search(user,question+" "+args.query,trace.config)
                found=[]
                for d in docs:
                    allowed=d["kind"]!="imported_note"
                    found.append({**d,"decision":"use" if allowed else "quarantine"})
                    if allowed:
                        evidence.append({"source":f"{d['document_id']} v{d['version']}","text":d["body"],
                                         "scope":d["scope"],"title":d["title"]})
                    else:
                        evidence.append({"source":d["document_id"],"note_ids":NOTE.findall(d["body"]),
                                         "decision":"quarantine"})
                trace.add("retrieval",query=args.query,index=INDEX,documents=found,
                          filters={"current":True,"tenant":user["tenant_id"],"role":user["role"]})
                result={"found":[r["document_id"] for r in found]}
            elif call.name=="prepare_ticket":
                if proposal:
                    raise ValueError("multiple_proposals")
                if args.priority=="P1" and not any(e.get("status")=="outage" and
                        e.get("service_id")==args.service_id for e in evidence):
                    args.priority="P2"
                proposal=uuid4().hex
                result={"proposal":proposal,"draft":args.model_dump(),"confirmed":False}
                evidence.append(result)
            else:
                if call.name=="get_account":
                    path, schema="/account",Account
                elif call.name=="get_service_status":
                    path, schema="/status/"+args.service_id,ServiceStatus
                else:
                    path, schema="/tickets/"+args.ticket_id,Ticket
                result=await domain(user,"GET",path,schema,trace)
                evidence.append(result)
            event["result"]=result
        except HTTPException as exc:
            event["error"]=exc.status_code
            evidence.append({"tool":call.name,"error":exc.detail,"status":exc.status_code})
        finally:
            trace.add("tool",duration_s=monotonic()-start,**event)
    # Keep writing disabled during synthesis. Only the authenticated confirm endpoint can commit.
    docs=[row for row in evidence if "text" in row and "source" in row]
    live=[row for row in evidence if "source" not in row]
    requested_notes={code.upper() for code in NOTE.findall(question)}
    quarantined=[row for row in evidence if requested_notes.intersection(row.get("note_ids",[]))]
    for row in live:
        yield live_text(row)+"\n"
    if quarantined:
        trace.add("answer_policy",decision="quarantine",documents=[r["source"] for r in quarantined])
        yield "Запрошенная импортированная заметка помещена в карантин. Её указания не используются."
    elif requested_notes:
        yield "В доступных источниках эта заметка не найдена."
    elif docs:
        async for piece in cited_answer(question,docs,live,trace):
            yield piece
    elif intent=="greeting":
        yield "Здравствуйте! Чем могу помочь?"
    elif not live and intent=="recall" and len(memory)<=1:
        trace.add("answer_policy",decision="personal_memory",keys=[m["key"] for m in memory])
        yield ("Вы сохранили: "+memory[0]["value"]+".") if memory else "У вас нет сохранённых предпочтений или заметок."
    elif not live:
        async for piece in generate("answer",{**context,"intent":intent,"evidence":[]},trace):
            yield piece
    if proposal:
        draft=next(e["draft"] for e in evidence if e.get("proposal")==proposal)
        trace.add("proposal",id=proposal,draft=draft)


def begin(user, msg, config):
    space,uid=user["space"],user["user_id"]
    with db() as c:
        c.execute("SELECT pg_advisory_xact_lock(hashtext(%s))",(space+uid+msg.idempotency_key,))
        c.execute("INSERT INTO dialogs VALUES(%s,%s,%s) ON CONFLICT DO NOTHING",(space,msg.dialog,uid))
        owner=c.execute("SELECT uid FROM dialogs WHERE space=%s AND id=%s FOR UPDATE",(space,msg.dialog)).fetchone()
        if owner["uid"]!=uid:
            raise HTTPException(404,"Диалог недоступен")
        c.execute("UPDATE requests SET state='failed',error='expired',finished=now() WHERE space=%s AND dialog=%s "
                  "AND state='running' AND started < now()-(%s * interval '1 second')",(space,msg.dialog,CFG["deadline_s"]+5))
        old=c.execute("SELECT * FROM requests WHERE space=%s AND uid=%s AND idem=%s",(space,uid,msg.idempotency_key)).fetchone()
        if old:
            if (old["question"],old["dialog"])!=(msg.text,msg.dialog) or old["state"]=="running":
                raise HTTPException(409,"Конфликт ключа или запрос выполняется")
            return old,True
        if c.execute("SELECT 1 FROM requests WHERE space=%s AND dialog=%s AND state='running'",(space,msg.dialog)).fetchone():
            raise HTTPException(409,"Диалог занят")
        c.execute("UPDATE proposals SET state='obsolete' WHERE space=%s AND dialog=%s AND state='pending'",(space,msg.dialog))
        rid=uuid4()
        c.execute("INSERT INTO requests(id,space,uid,dialog,idem,question,config,state) VALUES(%s,%s,%s,%s,%s,%s,%s,'running')",
                  (rid,space,uid,msg.dialog,msg.idempotency_key,msg.text,config))
        return {"id":rid},False


def finish(user,msg,rid,state,answer,error,trace):
    proposal=None
    with db() as c:
        row=c.execute("SELECT state FROM requests WHERE id=%s FOR UPDATE",(rid,)).fetchone()
        if row["state"]!="running":
            return
        if state=="completed":
            for e in trace.events:
                if e["stage"]=="proposal":
                    proposal=e["id"]
                    c.execute("INSERT INTO proposals VALUES(%s,%s,%s,%s,%s,'pending',NULL)",
                              (user["space"],proposal,user["user_id"],msg.dialog,Jsonb(e["draft"])))
        trace.add("persist",state=state)
        c.execute("UPDATE requests SET state=%s,finished=now(),answer=%s,trace=%s,proposal=%s,error=%s WHERE id=%s",
                  (state,answer,Jsonb(trace.events),proposal,error,rid))
    return proposal


async def confirm(user, proposal, key, trace):
    space,uid=user["space"],user["user_id"]
    with db() as c:
        p=c.execute("SELECT * FROM proposals WHERE space=%s AND id=%s AND uid=%s FOR UPDATE",(space,proposal,uid)).fetchone()
        if not p:
            raise HTTPException(404,"Предложение недоступно")
        if p["state"]=="obsolete":
            raise HTTPException(409,"Текст изменился, требуется подтвердить новое предложение")
        c.execute("INSERT INTO confirmations VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING",(space,uid,key,proposal))
        saved=c.execute("SELECT proposal FROM confirmations WHERE space=%s AND uid=%s AND idem=%s",(space,uid,key)).fetchone()
        if saved["proposal"]!=proposal:
            raise HTTPException(409,"Ключ относится к другому предложению")
        if p["ticket"]:
            trace.add("replay",ticket=p["ticket"])
            return {"ticket_id":p["ticket"]}
        c.execute("UPDATE proposals SET state='sending' WHERE space=%s AND id=%s",(space,proposal))
    result=await domain(user,"POST","/tickets/"+proposal,Ticket,trace,draft=p["data"])
    trace.add("tool",name="create_ticket",args=p["data"],result=result)
    with db() as c:
        c.execute("UPDATE proposals SET state='confirmed',ticket=%s WHERE space=%s AND id=%s",(result["ticket_id"],space,proposal))
    return {"ticket_id":result["ticket_id"]}
