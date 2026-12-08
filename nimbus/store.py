import hashlib
import hmac
import json
import os
import re
from pathlib import Path
from uuid import uuid4

import psycopg
from fastapi import Header, HTTPException
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

ROOT = Path(__file__).resolve().parents[1]
CFG = json.loads((ROOT / "config/agent.json").read_text())
FIXTURE = json.loads((ROOT / "data/service_state.json").read_text())
USERS = {row["user_id"]: row for row in FIXTURE["identities"]}


def db():
    return psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row, connect_timeout=3)


def schema():
    with db() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(733981)")
        conn.execute((ROOT / "nimbus/schema.sql").read_text())


def test_token(space, uid):
    payload = f"{space}.{uid}"
    signature = hmac.digest(os.environ["TEST_SECRET"].encode(), payload.encode(), "sha256").hex()
    return f"{payload}.{signature}"


def identity(authorization: str = Header(default="")):
    token = authorization.removeprefix("Bearer ")
    if token and authorization.startswith("Bearer "):
        for uid in USERS:
            if hmac.compare_digest(token.encode(), os.environ[f"TOKEN_{uid.upper()}"].encode()):
                return {**USERS[uid], "space": "live", "token": token}
        parts = token.split(".")
        if len(parts) == 3 and re.fullmatch(r"test-[0-9a-f]{32}", parts[0]) and parts[1] in USERS:
            if hmac.compare_digest(token.encode(), test_token(*parts[:2]).encode()):
                return {**USERS[parts[1]], "space": parts[0], "token": token}
    raise HTTPException(401, "Требуется токен пользователя")


def seed_space(space):
    with db() as conn:
        for row in FIXTURE["identities"]:
            conn.execute("INSERT INTO identities VALUES(%s,%s,%s) ON CONFLICT DO NOTHING",
                         (row["user_id"], row["tenant_id"], row["role"]))
        for row in FIXTURE["accounts"]:
            conn.execute("INSERT INTO accounts VALUES(%s,%s,%s) ON CONFLICT DO NOTHING",
                         (space, row["tenant_id"], Jsonb(row)))
        for row in FIXTURE["service_statuses"]:
            conn.execute("INSERT INTO statuses VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                         (space, row["region"], row["service_id"], Jsonb(row)))
        for row in FIXTURE["tickets"]:
            conn.execute("INSERT INTO tickets VALUES(%s,%s,%s,%s,NULL,%s) ON CONFLICT DO NOTHING",
                         (space, row["ticket_id"], row["user_id"], row["tenant_id"], Jsonb(row)))


def new_space():
    space = "test-" + uuid4().hex
    seed_space(space)
    return space


def fault(space, kind):
    if space == "live":
        return False
    with db() as conn:
        return bool(conn.execute("UPDATE faults SET remaining=remaining-1 WHERE space=%s AND kind=%s "
                                 "AND remaining>0 RETURNING kind", (space, kind)).fetchone())


def fingerprint():
    paths = sorted(p for folder in ("nimbus", "config") for p in (ROOT/folder).glob("*") if p.is_file())
    paths += [ROOT/"data/knowledge.jsonl", ROOT/"requirements.txt"]
    digest = hashlib.sha256()
    for path in paths:
        digest.update(path.name.encode() + b"\0" + path.read_bytes())
    return digest.hexdigest()[:16]


def safe_text(text):
    for key,secret in os.environ.items():
        if (key.startswith("TOKEN_") or key in {"TRACE_TOKEN","TEST_SECRET","DOMAIN_SECRET","LLM_API_KEY","DB_PASSWORD"}) and secret:
            text=text.replace(secret,"[redacted]")
    return re.sub(r"(?i)Bearer\s+[a-z0-9_.:/+=-]+","[redacted]",text)
