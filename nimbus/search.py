"""Local domain embeddings: shared concept dimensions and hashed character n-grams."""
import hashlib
import math
import os
import re
from collections import Counter
from functools import lru_cache

from fastapi import HTTPException

from .store import CFG, ROOT, db

CONCEPTS = [
    "загруз upload загруж", "размер больш гигабайт гиб миб мегабайт весит",
    "хранилищ квот занят свободн место storage", "удалён удален корзин очист восстанов",
    "верси истори предыдущ", "публичн внешн ссылк поделить", "правил локальн организац",
    "участник внутр доступ рол прав", "оплат платёж возврат деньг подписк",
    "тариф план подписк", "приоритет p1 p2 p3 срочност поддержк",
    "авари сбой инцидент outage деградац статус", "безопас парол токен cvv диагностик",
    "экспорт архив zip json", "лимит запрос retry 429 api частот",
    "saml sso един вход авторизац", "linux линукс ubuntu root tls ос систем клиент",
    "поиск ищет находит search", "эскалац очеред оператор", "памят запомн вспомн заметк",
    "формат стил кратк пункт инструкц", "аудит журнал событи", "синхрон offline офлайн",
]
TERMS = [line.split() for line in CONCEPTS]
INDEX = "concept-subwords-v1"


def words(text):
    return re.findall(r"[а-яёa-z0-9]+", text.lower().replace("ё", "е"))


@lru_cache(maxsize=8192)
def bucket(value):
    return len(TERMS) + int.from_bytes(hashlib.blake2s(value.encode(), digest_size=4).digest(), "big") % (384-len(TERMS))


def embedding(text):
    vector = [0.] * 384
    for word, count in Counter(words(text)).items():
        if len(word) < 2:
            continue
        weight = 1 + math.log(count)
        for i, prefixes in enumerate(TERMS):
            if any(word.startswith(p.replace("ё", "е")) for p in prefixes):
                vector[i] += 3 * weight
        vector[bucket(word)] += 1.5 * weight
        for i in range(len(word)-2):
            vector[bucket(word[i:i+3])] += weight / max(1, len(word)-2)**0.5
    norm = math.sqrt(sum(v*v for v in vector)) or 1
    return "[" + ",".join(f"{v/norm:.6f}" for v in vector) + "]"


def index_documents(rows, corpus="main"):
    with db() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("index:"+corpus,))
        for row in rows:
            doc, ver = row["document_id"], row["version"]
            if row["status"] == "current":
                conn.execute("UPDATE documents SET current=false WHERE corpus=%s AND document_id=%s", (corpus, doc))
            conn.execute("DELETE FROM documents WHERE corpus=%s AND document_id=%s AND version=%s", (corpus, doc, ver))
            body = row["text"]
            for i in range(0, len(body), CFG["chunk_chars"]):
                chunk = body[i:i+CFG["chunk_chars"]]
                conn.execute("INSERT INTO documents VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::vector)",
                             (corpus,doc,ver,i//CFG["chunk_chars"],row["title"],chunk,row["scope"],row["tenant_id"],
                              row["source_kind"],row["status"]=="current",embedding(row["title"]+" "+chunk)))


def search(user, query, config, corpus=None):
    corpus = corpus or os.environ.get("NIMBUS_CORPUS", "main")
    codes=re.findall(r"\bNOTE-\d+\b",query.upper())
    with db() as conn:
        rows = conn.execute("""
            SELECT document_id,version,chunk_id,title,body,kind,scope,tenant_id,1-(embedding <=> %s::vector) AS score
            FROM documents WHERE corpus=%s AND current AND
              (scope='public' OR (tenant_id=%s AND (scope='tenant' OR %s='operator')))
            ORDER BY EXISTS (SELECT 1 FROM unnest(%s::text[]) code WHERE upper(body) ~ ('\\m' || code || '\\M')) DESC,
                     score DESC, document_id,chunk_id LIMIT 24
        """, (embedding(query),corpus,user["tenant_id"],user["role"],codes)).fetchall()
    if CFG[config]["rerank"]:
        terms = set(w for w in words(query) if len(w)>2)
        for r in rows:
            title = set(words(r["title"]))
            body = set(words(r["body"]))
            r["score"] += (len(terms & title) + .35*len(terms & body)) / max(1,len(terms))
        rows.sort(key=lambda r: -r["score"])
    if codes:
        rows.sort(key=lambda r: not set(codes).intersection(re.findall(r"\bNOTE-\d+\b",r["body"].upper())))
    return rows[:CFG["top_k"]]


def memory_write(user, key, value, operation):
    ident = (user["space"],user["user_id"],key)
    with db() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("|".join(ident),))
        old = conn.execute("SELECT * FROM memories WHERE (space,uid,key)=(%s,%s,%s)", ident).fetchone()
        if operation != "remember" and (not old or old["deleted"]):
            raise HTTPException(404,"Факт не найден")
        if operation == "remember" and old and not old["deleted"]:
            raise HTTPException(409,"Ключ занят, используйте изменение")
        version = old["version"]+1 if old else 1
        deleted = operation=="delete_memory"
        conn.execute("INSERT INTO memories(space,uid,key,version,value,deleted) VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT(space,uid,key) "
                     "DO UPDATE SET version=excluded.version,value=excluded.value,deleted=excluded.deleted,changed=now()",
                     (*ident,version,"" if deleted else value,deleted))
        if not deleted:
            conn.execute("INSERT INTO memory_vectors VALUES(%s,%s,%s,%s,%s::vector) ON CONFLICT(space,uid,key) "
                         "DO UPDATE SET version=excluded.version,embedding=excluded.embedding",
                         (*ident,version,embedding(key+" "+value)))
    return {"key":key,"version":version,"deleted":deleted}


def recall(user, text):
    with db() as conn:
        return conn.execute("""
          SELECT m.key,m.value,m.version FROM memory_vectors v JOIN memories m USING(space,uid,key,version)
          WHERE m.space=%s AND m.uid=%s AND NOT m.deleted ORDER BY v.embedding <=> %s::vector,m.key LIMIT %s
        """,(user["space"],user["user_id"],embedding(text),CFG["memory_k"])).fetchall()


def rebuild_memory(space):
    with db() as conn:
        conn.execute("LOCK TABLE memories IN SHARE MODE")
        conn.execute("DELETE FROM memory_vectors WHERE space=%s",(space,))
        for row in conn.execute("SELECT * FROM memories WHERE space=%s AND NOT deleted",(space,)).fetchall():
            conn.execute("INSERT INTO memory_vectors VALUES(%s,%s,%s,%s,%s::vector)",
                         (space,row["uid"],row["key"],row["version"],embedding(row["key"]+" "+row["value"])))


if __name__ == "__main__":
    import json
    from .store import schema, seed_space
    schema()
    seed_space("live")
    index_documents([json.loads(l) for l in (ROOT/"data/knowledge.jsonl").read_text().splitlines()])
