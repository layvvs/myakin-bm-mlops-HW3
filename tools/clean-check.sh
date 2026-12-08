#!/bin/sh
# Only the freshly created project below is stopped and cleaned.
set -eu
repo=$(git rev-parse --show-toplevel)
mkdir -p "$repo/.runtime"
run_dir=$(mktemp -d "$repo/.runtime/clean-XXXXXXXX")
git clone --quiet --local "$repo" "$run_dir/checkout"
cd "$run_dir/checkout"
project="nimbus-verify-$(basename "$run_dir" | tr '[:upper:]' '[:lower:]')"
export COMPOSE_PROJECT_NAME="$project" COMPOSE_FILE=compose.yaml:compose.verify.yaml APP_PORT=0 TRACE_PORT=0
python3 tools/env.py
mkdir -p reports/results
for service in app domain traces runner; do
    if [ "$service" = app ]; then echo 'services:' > compose.verify.yaml; fi
    echo "  $service:" >> compose.verify.yaml
    echo "    image: $project:1" >> compose.verify.yaml
done
trap 'docker compose down --volumes >/dev/null' EXIT
make up seed
docker compose run --rm -T --no-deps runner python -m tools.reproduce write > "$run_dir/before.json"
make down
make up seed
make seed
docker compose run --rm -T --no-deps runner python -m tools.reproduce read > "$run_dir/after.json"
python3 - "$run_dir" "$repo" <<'PY'
import json,subprocess,sys
from pathlib import Path
run,repo=map(Path,sys.argv[1:])
before,after=[json.loads((run/(name+".json")).read_text()) for name in ("before","after")]
assert before==after
result=dict(commit=subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip(),
            before=before,after=after,operations=["fresh clone","up","seed","write","down","up","seed","seed","read"])
(repo/"reports/results/clean-clone.json").write_text(json.dumps(result,indent=2)+"\n")
print("Clean clone, repeat seed, restart and persistence verified.")
PY
