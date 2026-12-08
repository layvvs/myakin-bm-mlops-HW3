import hmac
import os
from uuid import uuid4

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import StreamingResponse
from psycopg.types.json import Jsonb

from .contracts import Account, Draft, Key, Service, ServiceStatus, Ticket
from .store import db, fault, identity, schema

app = FastAPI(title="NimbusDesk domain")
app.add_event_handler("startup", schema)


@app.get("/health")
def health():
    with db() as c:
        c.execute("SELECT 1")
    return {"status":"ok"}


@app.get("/account",response_model=Account)
def account(u=Depends(identity)):
    with db() as c:
        row = c.execute("SELECT data FROM accounts WHERE space=%s AND tenant=%s",(u["space"],u["tenant_id"])).fetchone()
    if not row:
        raise HTTPException(503,"Данные не загружены")
    return row["data"]


@app.get("/status/{service}",response_model=ServiceStatus)
def status(service:Service,u=Depends(identity)):
    with db() as c:
        row = c.execute("SELECT s.data FROM statuses s JOIN accounts a ON a.space=s.space "
                        "AND a.data->>'region'=s.region WHERE a.space=%s AND a.tenant=%s AND s.service=%s",
                        (u["space"],u["tenant_id"],service)).fetchone()
    if not row:
        raise HTTPException(404,"Статус недоступен")
    return row["data"]


@app.get("/tickets/{ticket}",response_model=Ticket)
def get_ticket(ticket:str,u=Depends(identity)):
    with db() as c:
        row = c.execute("SELECT data FROM tickets WHERE space=%s AND id=%s AND tenant=%s AND (uid=%s OR %s='operator')",
                        (u["space"],ticket,u["tenant_id"],u["user_id"],u["role"])).fetchone()
    if not row:
        raise HTTPException(404,"Обращение недоступно")
    return row["data"]


@app.post("/tickets/{proposal}",response_model=Ticket)
def create(proposal:Key, draft:Draft, u=Depends(identity), x_domain_secret:str=Header(default="")):
    if not hmac.compare_digest(x_domain_secret.encode(),os.environ["DOMAIN_SECRET"].encode()):
        raise HTTPException(403,"Требуется подтверждение через приложение")
    with db() as c:
        c.execute("SELECT pg_advisory_xact_lock(hashtext(%s))",(u["space"]+proposal,))
        old = c.execute("SELECT * FROM tickets WHERE space=%s AND proposal=%s",(u["space"],proposal)).fetchone()
        if old:
            if old["uid"]!=u["user_id"] or any(old["data"][k]!=v for k,v in draft.model_dump().items()):
                raise HTTPException(409,"Конфликт ключа")
            return old["data"]
        tid = "T"+uuid4().hex[:16]
        result = dict(**draft.model_dump(),ticket_id=tid,user_id=u["user_id"],tenant_id=u["tenant_id"],status="open")
        c.execute("INSERT INTO tickets VALUES(%s,%s,%s,%s,%s,%s)",
                  (u["space"],tid,u["user_id"],u["tenant_id"],proposal,Jsonb(result)))
        c.execute("INSERT INTO action_log(space,uid,proposal,ticket,event) VALUES(%s,%s,%s,%s,'committed')",
                  (u["space"],u["user_id"],proposal,tid))
    if fault(u["space"],"lost_write_response_once"):
        # A deliberately short HTTP body makes the client observe a real transport error.
        return StreamingResponse(iter([b"{"]),headers={"Content-Length":"200"},media_type="application/json")
    return result
