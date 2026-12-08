import argparse
import hashlib
import json
import os
import statistics
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from uuid import uuid4

import httpx

from nimbus.model import MODEL, REVISION
from nimbus.store import CFG, db, new_space
from .scenarios import RESULTS, cases, chat, dump, exercise, headers, server

APP="http://app:8000"
MIX=[("alice","Сколько дней хранится корзина на Team?"),("boris","Какой у нас действующий тариф?"),
     ("anton","Добрый день!"),("olga","Каков статус T101?"),("alice","Что сейчас с загрузкой у нас?")]


def stamp():
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")


def health(url=APP):
    for _ in range(12):
        try:
            r=httpx.get(url+"/health",timeout=6)
            r.raise_for_status()
            return r.json()
        except httpx.HTTPError:
            time.sleep(.5)
    raise RuntimeError("Application health unavailable")


def require_real(url,config):
    h=health(url)
    if not (h["domain"] and h["llm"] and h["current_chunks"] and h["config"]==config):
        raise RuntimeError(f"Unready service: {h}")
    if MODEL=="nimbus-test-double":
        raise RuntimeError("Evaluation requires a real LLM")
    return h


def evaluate(config,dev=False):
    out=RESULTS/("dev" if dev else "eval")/config/stamp()
    suite=cases("dev") if dev else cases("eval")+cases("own")
    if dev:
        suite=[suite[i] for i in (0,4,7,14,20)]
    with server(env={"CONFIG":config}) as url:
        grader_hash=hashlib.sha256((RESULTS.parents[1]/"tools/score.py").read_bytes()).hexdigest()
        manifest={"start":stamp(),"health":require_real(url,config),"config":CFG,"model":MODEL,"revision":REVISION,
                  "evaluator_sha256":grader_hash,
                  "cases":[c["case_id"] for c in suite],"attempts":1 if dev else 2}
        dump(out/"manifest.json",manifest)
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures={pool.submit(exercise,c,url,config):(c["case_id"],i) for i in range(1,manifest["attempts"]+1) for c in suite}
            for task in as_completed(futures):
                cid,i=futures[task]
                result=task.result()
                result.update(attempt=i,configuration=config,revision=REVISION)
                dump(out/f"{cid}-{i}.json",result)
                print(config,cid,i,flush=True)
    manifest["finished"]=stamp()
    dump(out/"manifest.json",manifest)


def percentile(rows,p):
    values=sorted(v for v in rows if v is not None)
    if not values: return None
    i=(len(values)-1)*p
    lo=int(i)
    return values[lo]+(values[min(lo+1,len(values)-1)]-values[lo])*(i-lo)


def load(config,n):
    h=require_real(APP,config)
    space=new_space()
    out=RESULTS/"load"/config/f"{stamp()}-c{n}.json"
    def send(index):
        uid,q=MIX[index%len(MIX)]
        with httpx.Client(timeout=120) as client:
            return dict(index=index,user=uid,text=q,**chat(client,APP,headers(space,uid),uuid4().hex,q))
    warm=send(0)
    start=time.monotonic()
    with ThreadPoolExecutor(max_workers=n) as pool:
        rows=list(pool.map(send,range(30)))
    elapsed=time.monotonic()-start
    with db() as c:
        traces={str(r["id"]):r["trace"] for r in c.execute("SELECT id,trace FROM requests WHERE space=%s",(space,)).fetchall()}
    for row in [warm,*rows]:
        row["llm"]=[{k:v for k,v in e.items() if k!="context"} for e in traces.get(row.get("id"),[]) if e["stage"]=="llm"]
    summary={"success":sum(r["state"]=="completed" for r in rows),"count":len(rows),"rps":30/elapsed,
             **{f"{key}_p{int(p*100)}":percentile([r[key] for r in rows],p) for key in ("ttft","duration") for p in (.5,.95)}}
    dump(out,{"config":config,"health":h,"parallel":n,"warmup":warm,"elapsed":elapsed,"rows":rows,"summary":summary})
    print(json.dumps(summary))


def main():
    p=argparse.ArgumentParser()
    p.add_argument("cmd",choices=["health","dev","eval","load","demo","gate"])
    p.add_argument("--concurrency",type=int,choices=[1,4,8],default=4)
    args=p.parse_args()
    config=os.environ.get("CONFIG","baseline")
    if args.cmd=="health":
        h=health()
        print(json.dumps(h,ensure_ascii=False,indent=2))
        if not h["domain"] or not h["pgvector"]: raise SystemExit(1)
    elif args.cmd in ("eval","dev"):
        evaluate(config,args.cmd=="dev")
    elif args.cmd=="load":
        load(config,args.concurrency)
    elif args.cmd=="demo":
        from .demo import demo
        demo()
    else:
        from .score import completed_run, gate, read
        for name in ("baseline","candidate"):
            run=read(completed_run(name)/"manifest.json")
            if (run["revision"],run["model"])!=(REVISION,MODEL):
                raise SystemExit("Изменились приложение или модель. Выполните make compare.")
        gate()


if __name__=="__main__":
    main()
