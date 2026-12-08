"""Observe durable state across a full compose down/up in a disposable clean clone."""
import json
import os
import sys

import httpx

from nimbus.store import db
from .scenarios import chat, server


def probe(mode):
    auth={"Authorization":"Bearer "+os.environ["TOKEN_ALICE"]}
    with server("tests.provider") as mock, server(env={"LLM_URL":mock+"/v1","LLM_MODEL":"nimbus-test-double"}) as url:
        with httpx.Client(timeout=10) as client:
            if mode=="write":
                client.post(url+"/memory/clean-proof",headers=auth,json={"value":"Linux"}).raise_for_status()
                msg=chat(client,url,auth,"clean-proof","draft","clean-message")
                assert msg["state"]=="completed"
                client.post(url+"/proposals/"+msg["proposal"]+"/confirm",headers=auth,json={"idempotency_key":"clean-confirm"}).raise_for_status()
            assert client.get(url+"/memory?q=clean-proof",headers=auth).json()[0]["value"]=="Linux"
            replay=chat(client,url,auth,"clean-proof","draft","clean-message")
            ack=client.post(url+"/proposals/"+replay["proposal"]+"/confirm",headers=auth,json={"idempotency_key":"clean-confirm"})
            ack.raise_for_status()
    with db() as c:
        docs=c.execute("SELECT count(*) AS n FROM documents WHERE current").fetchone()["n"]
        count=c.execute("SELECT count(*) AS n FROM tickets WHERE space='live' AND proposal IS NOT NULL").fetchone()["n"]
    assert (docs,count)==(22,1)
    print(json.dumps({"request":replay["id"],"proposal":replay["proposal"],"ticket":ack.json()["ticket_id"],
                      "current_chunks":docs,"created_tickets":count,"memory":"Linux"}))


if __name__=="__main__": probe(sys.argv[1])
