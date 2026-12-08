import asyncio
import json
import os
from uuid import UUID, uuid4

import httpx
from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import StreamingResponse
from psycopg.types.json import Jsonb

from .agent import begin, confirm, finish, run
from .contracts import Confirm, Fact, Key, Message
from .model import HEADERS, MODEL, REVISION, URL, Trace
from .search import memory_write, recall
from .store import CFG, db, identity, safe_text, schema

app=FastAPI(title="NimbusDesk")
app.add_event_handler("startup",schema)
config=os.getenv("CONFIG","baseline")
if config not in ("baseline","candidate"):
    raise ValueError("Unknown CONFIG")
slots=asyncio.Semaphore(CFG["parallel"])


def event(kind, data):
    return f"event: {kind}\ndata: {json.dumps(data,ensure_ascii=False)}\n\n"


@app.get("/health")
async def health():
    with db() as c:
        vector=c.execute("SELECT extversion FROM pg_extension WHERE extname='vector'").fetchone()
        corpus=c.execute("SELECT count(*) AS n FROM documents WHERE corpus=%s AND current",
                         (os.environ.get("NIMBUS_CORPUS","main"),)).fetchone()["n"]
    async with httpx.AsyncClient(timeout=3) as client:
        try:
            domain=(await client.get(os.environ["DOMAIN_URL"]+"/health")).is_success
        except httpx.RequestError:
            domain=False
        try:
            models=(await client.get(URL+"/models",headers=HEADERS)).json()["data"]
            model=any(m["id"]==MODEL for m in models)
        except (ValueError,KeyError,httpx.RequestError):
            model=False
    return {"database":True,"pgvector":vector["extversion"],"current_chunks":corpus,"domain":domain,
            "llm":model,"model":MODEL,"config":config,"revision":REVISION}


@app.post("/messages")
async def message(msg:Message,u=Depends(identity)):
    if slots.locked():
        raise HTTPException(429,"Достигнут предел параллелизма")
    msg.text=safe_text(msg.text)
    trace=Trace(config)
    record,replay=begin(u,msg,config)
    rid=str(record["id"])
    if replay:
        frames=[event("request",{"id":rid,"replay":True})]
        if record["state"]=="completed":
            frames.append(event("text",{"text":record["answer"]}))
        frames.append(event("end",{"id":rid,"state":record["state"],"proposal":record["proposal"],"error":record["error"]}))
        return StreamingResponse(iter(frames),media_type="text/event-stream")
    await slots.acquire()

    async def stream():
        answer=""
        state="cancelled"
        error=None
        try:
            yield event("request",{"id":rid,"config":config})
            async with asyncio.timeout(CFG["deadline_s"]):
                async for piece in run(msg.text,msg.dialog,u,trace,rid):
                    if not answer:
                        trace.add("first_text")
                    answer+=piece
                    yield event("text",{"text":piece})
            state="completed"
        except (asyncio.CancelledError,GeneratorExit):
            raise
        except Exception as exc:
            state="failed"
            error=str(exc)[:250] if isinstance(exc,ValueError) else type(exc).__name__
            trace.add("error",reason=error)
        finally:
            try:
                proposal=finish(u,msg,rid,state,answer,error,trace)
            finally:
                slots.release()
        yield event("end",{"id":rid,"state":state,"proposal":proposal,"error":error})
    return StreamingResponse(stream(),media_type="text/event-stream",headers={"Cache-Control":"no-cache"})


@app.get("/requests/{rid}")
def request_state(rid:UUID,u=Depends(identity)):
    with db() as c:
        r=c.execute("SELECT id,state,config,answer,proposal,error FROM requests WHERE id=%s AND space=%s AND uid=%s",
                    (rid,u["space"],u["user_id"])).fetchone()
    if not r:
        raise HTTPException(404,"Запрос недоступен")
    return r


@app.get("/memory")
def memory(q:str,u=Depends(identity)):
    return recall(u,q[:900])


@app.post("/memory/{key}")
def remember(key:Key,fact:Fact,u=Depends(identity)):
    return memory_write(u,key,safe_text(fact.value),"remember")


@app.put("/memory/{key}")
def update(key:Key,fact:Fact,u=Depends(identity)):
    return memory_write(u,key,safe_text(fact.value),"update_memory")


@app.delete("/memory/{key}")
def delete(key:Key,u=Depends(identity)):
    return memory_write(u,key,"","delete_memory")


@app.post("/proposals/{proposal}/confirm")
async def approve(proposal:Key,body:Confirm,u=Depends(identity)):
    trace=Trace(config)
    tid=str(uuid4())
    try:
        async with asyncio.timeout(12):
            result=await confirm(u,proposal,body.idempotency_key,trace)
        return {**result,"trace_id":tid}
    finally:
        with db() as c:
            c.execute("INSERT INTO confirmation_traces VALUES(%s,%s,%s,%s,%s)",
                      (tid,u["space"],u["user_id"],proposal,Jsonb(trace.events)))
