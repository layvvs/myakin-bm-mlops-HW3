"""Verify that every reported result has a raw attempt and came from the frozen configuration."""
import json
import hashlib
from pathlib import Path

from .score import CASES, RESULTS, ROOT, evaluate, read


def check():
    quality=read(RESULTS/"quality.json")
    spaces=set()
    for config,q in quality.items():
        d=ROOT/q["run"]
        rows=q["rows"]
        assert len(rows)==72 and {(r["id"],r["attempt"]) for r in rows}=={(cid,i) for cid in CASES for i in (1,2)}
        for row in rows:
            raw=read(d/f'{row["id"]}-{row["attempt"]}.json')
            verdict=evaluate(raw)
            assert all(row[k]==value for k,value in verdict.items())
            assert raw["space"] not in spaces
            spaces.add(raw["space"])
            assert raw["revision"]==q["revision"] and raw["configuration"]==config
            for r in raw["state"]["requests"]:
                assert r["config"]==config
                assert r["trace"][0]["revision"]==q["revision"]
        assert q["metrics"]["full"]==[sum(r["success"] for r in rows),72]
    release=read(RESULTS/"release.json")
    model=release["selected"]
    latencies=read(RESULTS/"timing.json")
    assert len(latencies)==2
    for n in (1,4,8):
        p=sorted((RESULTS/"load"/model).glob(f"*-c{n}.json"))[-1]
        run=read(p)
        assert run["health"]["revision"]==quality[model]["revision"] and run["health"]["model"]==quality[model]["model"]
        assert run["parallel"]==n and len(run["rows"])==30 and run["warmup"]
        assert len(set(r["index"] for r in run["rows"]))==30
        assert run["summary"]==release["load"][str(n)]
    assert [s["history_turns"] for s in read(RESULTS/"demo.json")["switches"]]==[0,1,2]
    assert "OK" in (RESULTS/"tests.txt").read_text()
    for name in ("ordinary","multiple","write-retry","limit"):
        saved=read(RESULTS/"traces"/(name+".json"))
        events=saved["requests"][0]["trace"] if "requests" in saved else saved["trace"]
        assert events[0]["revision"]==quality[model]["revision"]
    walkthrough=read(RESULTS/"walkthrough.json")
    writes=walkthrough["state"]["tickets"]
    acks=[s["output"] for s in walkthrough["steps"] if "confirm" in s["input"]["operation"]]
    assert len(writes)==1 and len(acks)==2 and all(a["body"]["ticket_id"]==writes[0]["id"] for a in acks)
    health=read(RESULTS/"health.json")
    assert health["database"] and health["domain"] and health["llm"] and health["current_chunks"]==22
    assert (health["revision"],health["config"])==(quality[model]["revision"],model)
    transfer=read(RESULTS/"transfer.json")
    assert transfer["health"]["revision"]==health["revision"]
    assert len(transfer["checks"])==12 and all(row["passed"] for row in transfer["checks"])
    audit=read(RESULTS/"citation-audit.json")
    assert audit["revision"]==health["revision"] and len(audit["rows"])==40
    tagged={m["request"] for q in quality.values() for r in q["rows"] for m in r["messages"] if m["expected_sources"]}
    assert tagged=={r["request_id"] for r in audit["rows"]}
    for r in audit["rows"]:
        raw=read(RESULTS.parent/r["raw"])
        answer=next(s["output"]["answer"] for s in raw["steps"] if s["output"].get("id")==r["request_id"])
        assert r["score"] in (0,1,2) and r["reason"]
        assert hashlib.sha256(answer.strip().encode()).hexdigest().startswith(r["answer_sha256_12"])
    clean=read(RESULTS/"clean-clone.json")
    assert clean["before"]==clean["after"] and clean["after"]["created_tickets"]==1
    assert clean["commit"]==read(RESULTS/"environment.json")["implementation_commit"]
    env=ROOT/".env"
    if env.exists():
        secrets=[v for line in env.read_text().splitlines() if "=" in line
                 for k,v in [line.split("=",1)] if v and (k.startswith("TOKEN_") or k.endswith(("SECRET","PASSWORD","API_KEY","_TOKEN")))]
        for file in RESULTS.rglob("*"):
            if file.is_file():
                text=file.read_text()
                assert not any(s in text for s in secrets),f"Credential in {file}"
    print(f"OK: {len(spaces)} isolated real attempts, 90 load requests, 12 transfer checks, clean clone, rollback, tests and four traces.")


if __name__=="__main__": check()
