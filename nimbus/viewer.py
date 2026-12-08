import hmac
import html
import json
import os
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials

from .store import db, schema

app=FastAPI(title="NimbusDesk traces")
app.add_event_handler("startup",schema)
auth=HTTPBasic()


def operator(creds:HTTPBasicCredentials=Depends(auth)):
    if creds.username!="operator" or not hmac.compare_digest(creds.password.encode(),os.environ["TRACE_TOKEN"].encode()):
        raise HTTPException(401,headers={"WWW-Authenticate":"Basic"})


@app.get("/",response_class=HTMLResponse,dependencies=[Depends(operator)])
def index():
    with db() as c:
        rows=c.execute("SELECT id,config,state,started FROM requests ORDER BY started DESC LIMIT 100").fetchall()
    return "<meta charset=utf-8><h1>Последние запросы</h1>"+"".join(
        f'<p><a href="/{r["id"]}">{r["id"]}</a> {r["started"]} · {r["config"]} · {r["state"]}</p>' for r in rows)


@app.get("/{rid}",response_class=HTMLResponse,dependencies=[Depends(operator)])
def show(rid:UUID):
    with db() as c:
        r=c.execute("SELECT * FROM requests WHERE id=%s",(rid,)).fetchone()
        if not r:
            r=c.execute("SELECT * FROM confirmation_traces WHERE id=%s",(rid,)).fetchone()
        if not r:
            raise HTTPException(404)
    return "<meta charset=utf-8><pre style='white-space:pre-wrap'>"+html.escape(json.dumps(r,ensure_ascii=False,indent=2,default=str))+"</pre>"
