"""Controlled HTTP double for protocol and fault tests. No fixture answers."""
import asyncio
import json
from collections import Counter

from fastapi import FastAPI, HTTPException
from fastapi.responses import StreamingResponse

app=FastAPI()
seen=Counter()


@app.get("/v1/models")
def models():
    return {"data":[{"id":"nimbus-test-double"}]}


@app.post("/v1/chat/completions")
async def generate(body:dict):
    ctx=json.loads(body["messages"][1]["content"])
    q=ctx["question"]
    phase=body.get("response_format",{}).get("json_schema",{}).get("name","answer")
    planner=phase=="planner"
    seen[(q,planner)]+=1
    if planner and seen[(q,planner)]==1:
        if q.startswith("429") or q.startswith("503"):
            raise HTTPException(int(q[:3]))
        if q.startswith("timeout"):
            await asyncio.sleep(1)
    if q.startswith("slow"):
        await asyncio.sleep(.3)
    if planner:
        calls=[]
        if "draft" in q:
            calls=[dict(name="prepare_ticket",args={"service_id":"search","subject":q,"description":"Пример","priority":"P3"})]
        elif "ticket" in q:
            calls=[dict(name="get_ticket",args={"ticket_id":q.split()[-1]})]
        elif "account" in q:
            calls=[dict(name="get_account",args={})]
        elif "lookup" in q:
            calls=[dict(name="search_knowledge",args={"query":q[7:]})]
        elif "direct-write" in q:
            calls=[dict(name="create_ticket",args={})]
        elif "unknown" in q:
            calls=[dict(name="other",args={})]
        elif "invalid" in q:
            calls=[dict(name="get_account",args={"extra":1})]
        elif "limit" in q:
            calls=[dict(name="get_account",args={})]*5
        elif "repeat" in q:
            calls=[dict(name="get_account",args={})]*2
        output=json.dumps({"calls":calls},ensure_ascii=False)
    elif phase=="select":
        output=json.dumps({"sources":[ctx["evidence"][0]["number"]]})
    else:
        output=json.dumps([ctx["memory"],ctx["evidence"]],ensure_ascii=False)

    async def events():
        def frame(piece):
            return "data: "+json.dumps({"choices":[{"delta":{"content":piece}}]})+"\n\n"
        yield frame(output)
        if not planner and q.startswith("partial"):
            return
        if not planner and q.startswith("disconnect"):
            await asyncio.sleep(4)
        yield 'data: {"choices":[],"usage":{"prompt_tokens":25,"completion_tokens":6}}\n\n'
        yield "data: [DONE]\n\n"
    return StreamingResponse(events(),media_type="text/event-stream")
