"""Create local credentials once, shared by the compose services."""
import secrets
from pathlib import Path

path = Path(".env")
if not path.exists():
    with path.open("x") as out:
        path.chmod(0o600)
        for name in ["DB_PASSWORD", "TEST_SECRET", "DOMAIN_SECRET", "TRACE_TOKEN",
                     "TOKEN_ALICE", "TOKEN_ANTON", "TOKEN_OLGA", "TOKEN_BORIS"]:
            print(f"{name}={secrets.token_urlsafe(32)}", file=out)
        print("LLM_URL=http://host.docker.internal:8182/v1", file=out)
        print("LLM_MODEL=qwen2.5-7b-instruct", file=out)
