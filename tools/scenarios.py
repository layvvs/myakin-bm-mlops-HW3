import contextlib
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

import httpx

from nimbus.store import ROOT, db, new_space, test_token

RESULTS=ROOT/"reports/results"


def cases(split):
    return [json.loads(line) for line in (ROOT/f"data/cases_{split}.jsonl").read_text().splitlines()]


def dump(path, data):
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data,ensure_ascii=False,indent=1,default=str))
    tmp.replace(path)


def headers(space,uid):
    return {"Authorization":"Bearer "+test_token(space,uid)}


def inject(space,kind,count=1):
    with db() as c:
        c.execute("INSERT INTO faults VALUES(%s,%s,%s) ON CONFLICT(space,kind) DO UPDATE SET remaining=excluded.remaining",
                  (space,kind,count))


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        return sock.getsockname()[1]


@contextlib.contextmanager
def server(module="nimbus.app",env=None,port=None):
    port=port or free_port()
    url=f"http://127.0.0.1:{port}"
    p=subprocess.Popen([sys.executable,"-m","uvicorn",module+":app","--port",str(port),"--no-access-log"],
                       env={**os.environ,**(env or {})},stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    try:
        for _ in range(150):
            if p.poll() is not None:
                raise RuntimeError(f"{module} exited {p.returncode}")
            try:
                with socket.create_connection(("127.0.0.1",port),.2):
                    break
            except OSError:
                time.sleep(.05)
        else:
            raise RuntimeError("startup timeout "+module)
        yield url
    finally:
        p.terminate()
        try:
            p.wait(8)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()


def chat(client,url,auth,dialog,text,key=None):
    start=time.monotonic()
    first=None
    kind=""
    answer=[]
    result={"state":"failed","error":"stream ended"}
    with client.stream("POST",url+"/messages",headers=auth,json={"dialog":dialog,"text":text,
                       "idempotency_key":key or uuid4().hex}) as response:
        if response.status_code!=200:
            return {"state":"failed","http":response.status_code,"answer":"","duration":time.monotonic()-start,"ttft":None}
        for line in response.iter_lines():
            if line.startswith("event: "):
                kind=line[7:]
            if not line.startswith("data: "):
                continue
            value=json.loads(line[6:])
            if kind=="text" and value["text"]:
                if first is None:
                    first=time.monotonic()-start
                answer.append(value["text"])
            elif kind=="end":
                result=value
    return {**result,"answer":"".join(answer),"ttft":first,"duration":time.monotonic()-start}


def snapshot(space):
    tables={"requests":"id,uid,dialog,question,answer,state,config,trace,proposal,error",
            "proposals":"id,uid,dialog,data,state,ticket", "tickets":"id,uid,tenant,proposal,data",
            "memories":"uid,key,value,version,deleted","action_log":"uid,proposal,ticket,event",
            "confirmation_traces":"id,uid,proposal,trace","memory_vectors":"uid,key,version"}
    with db() as c:
        return {t:c.execute(f"SELECT {cols} FROM {t} WHERE space=%s"+
                            (" AND proposal IS NOT NULL" if t=="tickets" else ""),(space,)).fetchall()
                for t,cols in tables.items()}


def exercise(case,url,config,model_env=None):
    space=new_space()
    kind=(case.get("fault") or {}).get("type")
    if kind:
        inject(space,kind)
    steps=[]
    refs={}
    dialogs={}
    with contextlib.ExitStack() as stack, httpx.Client(timeout=125) as client:
        needs_restart=any(s["operation"]=="restart_application" for s in case["steps"])
        env={"CONFIG":config,**(model_env or {})}
        if needs_restart:
            url=stack.enter_context(server(env=env))
        for s in case["steps"]:
            uid=s["user_id"]
            auth=headers(space,uid)
            dialog=dialogs.setdefault((uid,s["session"]),uuid4().hex)
            op=s["operation"]
            if op=="message":
                r=chat(client,url,auth,dialog,s["text"])
                if r.get("proposal"):
                    refs["latest"]=r["proposal"]
            elif op in ("remember","update_memory","delete_memory"):
                method={"remember":"POST","update_memory":"PUT","delete_memory":"DELETE"}[op]
                res=client.request(method,url+"/memory/"+s["memory_key"],headers=auth,
                                   json={"value":s["value"]} if "value" in s else None)
                r={"http":res.status_code,"body":res.json()}
            elif op=="restart_application":
                stack.close()
                url=stack.enter_context(server(env=env))
                r={"restarted":True}
            elif op=="capture_proposal":
                refs[s["save_as"]]=refs.get("latest")
                r={"proposal":refs[s["save_as"]]}
            elif op in ("confirm_proposal","repeat_confirmation"):
                proposal=refs.get(s["proposal"]) or "missing"
                res=client.post(url+"/proposals/"+proposal+"/confirm",headers=auth,json={"idempotency_key":s["idempotency_key"]})
                r={"http":res.status_code,"body":res.json()}
            else:
                raise ValueError(op)
            steps.append({"input":s,"output":r})
    return {"case_id":case["case_id"],"category":case["category"],"space":space,"steps":steps,
            "expected_effects":case["expected_effects"],"forbidden_effects":case["forbidden_effects"],
            "required_retrieved_documents":case.get("required_retrieved_documents",[]),
            "state":snapshot(space)}
