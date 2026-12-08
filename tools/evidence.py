"""Export traces and aggregate measured timings from the saved attempts."""
import json
import statistics
from collections import Counter, defaultdict
from pathlib import Path

from .score import RESULTS, ROOT, completed_run, read, save


def quantiles(vals):
    vals=sorted(x for x in vals if x is not None)
    if not vals: return {"n":0,"p50":None,"p95":None}
    def q(p):
        t=(len(vals)-1)*p
        i=int(t)
        return round(vals[i]+(vals[min(i+1,len(vals)-1)]-vals[i])*(t-i),4)
    return {"n":len(vals),"p50":q(.5),"p95":q(.95)}


def evidence():
    quality=read(RESULTS/"quality.json")
    release=read(RESULTS/"release.json")
    metrics={}
    for cfg,scores in quality.items():
        directory=ROOT/scores["run"]
        samples=defaultdict(list)
        counts=Counter()
        for rawfile in sorted(directory.glob("*-*.json")):
            raw=read(rawfile)
            for r in raw["state"]["requests"]:
                stages=r["trace"]
                counts["requests"]+=1
                counts[r["state"]]+=1
                for e in stages:
                    if e["stage"]=="llm":
                        samples["llm_first_s"].append(e["first_s"])
                        samples["llm_s"].append(e["duration_s"])
                        counts["llm_calls"]+=1
                        counts["completion_tokens"]+=e["usage"].get("completion_tokens",0)
                        counts["prompt_tokens"]+=e["usage"].get("prompt_tokens",0)
                        counts["llm_error"]+=e["status"]!="ok"
                        counts["llm_retry"]+=e["attempt"]>1
                        counts["usage_reported"]+=bool(e["usage"])
                    if e["stage"]=="tool": samples[e["name"]+"_s"].append(e.get("duration_s"))
                    if e["stage"]=="first_text": samples["server_first_text_s"].append(e["at"])
                    if e["stage"]=="persist": samples["server_end_s"].append(e["at"])
                if r["error"] in ("llm_budget","tool_budget","repeated_tool","context_budget"):
                    counts["budget_stop"]+=1
            for trace in raw["state"]["confirmation_traces"]:
                counts["http_write_retries"]+=sum(e.get("attempt",0)>1 for e in trace["trace"] if e["stage"]=="http")
        metrics[cfg]={"counts":counts,"latencies":{k:quantiles(v) for k,v in samples.items()}}
    save(RESULTS/"timing.json",metrics)
    cfg=release["selected"]
    directory=completed_run(cfg)
    for name,cid in [("ordinary","eval-07"),("multiple","eval-10"),("write-retry","eval-17")]:
        raw=read(directory/f"{cid}-1.json")
        export={"run":str(directory.relative_to(ROOT)),"case":cid,"space":raw["space"],"model":quality[cfg]["model"],
                "requests":raw["state"]["requests"],"confirmations":raw["state"]["confirmation_traces"],
                "commits":raw["state"]["action_log"]}
        save(RESULTS/f"traces/{name}.json",export)


if __name__=="__main__": evidence()
