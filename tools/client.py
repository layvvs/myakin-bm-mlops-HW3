"""CLI for the local agent. Credentials come from the environment or .env."""
import argparse
import json
import os
import sys
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--user",choices=["alice","anton","olga","boris"],default="alice")
    p.add_argument("--dialog",default="demo")
    p.add_argument("--key",default=None,help="Idempotency key for a message or confirmation")
    cmds=p.add_subparsers(dest="cmd",required=True)
    cmds.add_parser("ask").add_argument("text")
    cmds.add_parser("confirm").add_argument("proposal")
    for name in ("remember","update","forget"):
        cmd=cmds.add_parser(name)
        cmd.add_argument("name")
        if name!="forget": cmd.add_argument("value")
    opts=p.parse_args()
    path=Path(__file__).resolve().parents[1]/".env"
    env=dict(line.split("=",1) for line in path.read_text().splitlines() if "=" in line) if path.is_file() else {}
    env.update(os.environ)
    key=opts.key or uuid4().hex
    if opts.cmd=="ask":
        method,route,body="POST","/messages",{"text":opts.text,"dialog":opts.dialog,"idempotency_key":key}
    elif opts.cmd=="confirm":
        method,route,body="POST","/proposals/"+opts.proposal+"/confirm",{"idempotency_key":key}
    else:
        method={"remember":"POST","update":"PUT","forget":"DELETE"}[opts.cmd]
        route="/memory/"+opts.name
        body={"value":opts.value} if opts.cmd!="forget" else None
    url="http://127.0.0.1:"+env.get("APP_PORT","8180")+route
    req=Request(url,method=method,data=json.dumps(body).encode() if body else None,headers={
        "Authorization":"Bearer "+env["TOKEN_"+opts.user.upper()],"Content-Type":"application/json"})
    try:
        with urlopen(req,timeout=115) as response:
            if opts.cmd!="ask":
                print(response.read().decode())
                return
            kind=""
            for raw in response:
                line=raw.decode().rstrip()
                if line.startswith("event: "):
                    kind=line[7:]
                if line.startswith("data: "):
                    data=json.loads(line[6:])
                    if kind=="text":
                        print(data["text"],end="",flush=True)
                    elif kind=="end":
                        print("\n"+json.dumps(data,ensure_ascii=False))
                        if data["state"]!="completed":
                            raise SystemExit(1)
    except HTTPError as exc:
        sys.exit(f"{exc.code} {exc.read().decode()}")


if __name__=="__main__":
    main()
