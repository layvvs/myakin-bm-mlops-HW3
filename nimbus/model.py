import asyncio
import json
import os
from time import monotonic

import httpx

from .contracts import plan_schema
from .store import CFG, ROOT, fingerprint

PROMPTS = {k:(ROOT/f"config/{k}.txt").read_text() for k in ("planner","select","answer")}
REVISION = fingerprint()
URL = os.environ["LLM_URL"].rstrip("/")
MODEL = os.environ["LLM_MODEL"]
HEADERS = {"Authorization":"Bearer "+os.environ["LLM_API_KEY"]} if os.getenv("LLM_API_KEY") else {}


def compact(value):
    return json.dumps(value,ensure_ascii=False,separators=(",",":"))


class Trace:
    def __init__(self, config):
        self.start = monotonic()
        self.events = []
        self.calls = 0
        self.config = config
        self.emitted = False
        self.add("request",revision=REVISION,config=config,model=MODEL)

    def add(self, stage, **fields):
        self.events.append({"stage":stage,"at":round(monotonic()-self.start,5),**fields})


def fit(stage, data):
    data = {**data, "history":list(data["history"]), "memory":list(data["memory"])}
    if "evidence" in data:
        data["evidence"] = list(data["evidence"])
    # Drop whole units so a citation never points to a truncated statement.
    while len((PROMPTS[stage]+compact(data)).encode()) > CFG["context_bytes"]:
        if data["history"]:
            data["history"].pop(0)
        elif len(data.get("evidence",[]))>1:
            data["evidence"].pop()
        elif data["memory"]:
            data["memory"].pop()
        else:
            raise ValueError("context_budget")
    return data


async def generate(stage, data, trace, *, response_schema=None):
    data = fit(stage,data)
    messages = [{"role":"system","content":PROMPTS[stage]},{"role":"user","content":compact(data)}]
    payload = {"model":MODEL,"messages":messages,"stream":True,"stream_options":{"include_usage":True},
               "temperature":CFG["temperature"],"seed":CFG["seed"],
               "max_tokens":CFG[{"select":"select_tokens","planner":"plan_tokens","answer":"answer_tokens"}[stage]]}
    if stage=="planner":
        response_schema=plan_schema()
    if response_schema is not None:
        payload["response_format"]={"type":"json_schema","json_schema":{"name":stage,"schema":response_schema}}
    for attempt in range(2):
        if trace.calls>=CFG["max_llm_calls"]:
            raise ValueError("llm_budget")
        trace.calls += 1
        start = monotonic()
        entry = {"phase":stage,"attempt":attempt+1,"prompt":stage+"@"+REVISION,"model":MODEL,
                 "temperature":CFG["temperature"],"seed":CFG["seed"],"max_tokens":payload["max_tokens"],
                 "context":data,"status":"running","first_s":None,"usage":{}}
        trace.add("llm",**entry)
        span = trace.events[-1]
        seen = False
        try:
            async with httpx.AsyncClient(timeout=CFG["provider_timeout_s"]) as http:
                async with http.stream("POST",URL+"/chat/completions",json=payload,headers=HEADERS) as response:
                    response.raise_for_status()
                    done = False
                    async for line in response.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        line = line[5:].strip()
                        if line=="[DONE]":
                            done=True
                            break
                        frame=json.loads(line)
                        if frame.get("usage"):
                            span["usage"]=frame["usage"]
                        for choice in frame.get("choices",[]):
                            piece=choice.get("delta",{}).get("content")
                            if piece:
                                if not seen:
                                    span["first_s"]=round(monotonic()-start,5)
                                seen=True
                                yield piece
                    if not done or not seen:
                        raise httpx.ReadError("incomplete_stream")
            span["status"]="ok"
            return
        except (httpx.HTTPError,ValueError) as exc:
            code = exc.response.status_code if isinstance(exc,httpx.HTTPStatusError) else type(exc).__name__
            span.update(status="error",error=code)
            if attempt or (stage=="answer" and seen) or (stage=="planner" and seen) or (isinstance(code,int) and code!=429 and code<500):
                raise
            await asyncio.sleep(.12)
        finally:
            span["duration_s"]=round(monotonic()-start,5)
            if span["status"]=="running":
                span["status"]="cancelled"
            usage=span["usage"]
            rates=[os.getenv("PRICE_INPUT_PER_M"),os.getenv("PRICE_OUTPUT_PER_M")]
            if all(rates) and "prompt_tokens" in usage and "completion_tokens" in usage:
                span["cost"]=(float(rates[0])*usage["prompt_tokens"]+float(rates[1])*usage["completion_tokens"])/1e6
            else:
                span["cost"]=None
                span["cost_note"]="no configured tariff or provider usage"
