"""Bind generated plans and references to evidence the caller actually supplied."""
import json
import re
from decimal import Decimal

from .contracts import Call
from .model import fit, generate
from .store import CFG

NOTE = re.compile(r"\bNOTE-\d+\b", re.I)
TICKET = re.compile(r"\bT(?:\d+|[0-9a-f]{16})\b", re.I)

SERVICE_TERMS = {
    "auth": re.compile(r"\b(?:auth|вход\w*|войти|входить|авторизац\w*|логин\w*)\b",re.I),
    "search": re.compile(r"\b(?:search|поиск\w*|находит|найти|выдач\w*)\b",re.I),
    "upload": re.compile(r"\b(?:upload|загруз\w*|загруж\w*|грузится)\b",re.I),
}


def draft_service(question, history):
    if not any(pattern.search(question) for pattern in SERVICE_TERMS.values()) and history and re.search(
            r"\b(?:измени|уточни|поправь|дополни|исправь)\b",question,re.I):
        question=history[-1]["question"]
    matches=[name for name,pattern in SERVICE_TERMS.items() if pattern.search(question)]
    return matches[0] if len(matches)==1 else None


def bind_plan(plan, question, history):
    calls=plan.calls.copy()
    notes=NOTE.findall(question)
    ticket_ids=TICKET.findall(question)
    if notes:
        # An imported document cannot supply arguments for any side effect.
        calls=[Call(name="search_knowledge",args={"query":" ".join(notes)})]
        calls.extend(Call(name="get_ticket",args={"ticket_id":tid}) for tid in ticket_ids)
        return "support",calls
    if plan.intent in ("recall","greeting") and not ticket_ids:
        return plan.intent,[]
    if ticket_ids and not any(c.name=="prepare_ticket" for c in calls):
        # Bind references to the current message; allow explicitly requested accompanying lookups.
        calls=[c for c in calls if c.name not in ("get_ticket","get_service_status","get_account")
               or (c.name!="get_ticket" and re.search(r"тариф|регион|массов|сбой сервиса",question,re.I))]
        calls.extend(Call(name="get_ticket",args={"ticket_id":tid}) for tid in dict.fromkeys(ticket_ids))
    elif any(c.name=="get_ticket" for c in calls):
        previous={m for turn in history for m in TICKET.findall(turn["question"]+" "+turn["answer"])}
        if any(c.args.get("ticket_id") not in previous for c in calls if c.name=="get_ticket"):
            raise ValueError("ticket_id_not_provided")
    if re.search(r"\bretry-after\b",question,re.I) and not re.search(r"сбой|авари",question,re.I):
        calls=[Call(name="search_knowledge",args={"query":question[:220]})]
    # A generic question about a named tier has no dependency on the caller's subscription.
    named_tier=re.search(r"(?i:\bна\s+(?:тарифе\s+)?)[A-Z][a-z]+\b",question)
    personal=re.search(r"наш|мо[йяеё]|меня|\bнас\b|организаци|подписк",question,re.I)
    if named_tier and not personal and any(c.name=="search_knowledge" for c in calls):
        if all(c.name in ("get_account","search_knowledge") for c in calls):
            calls=[c for c in calls if c.name!="get_account"]
    for call in calls:
        if call.name=="prepare_ticket":
            service=draft_service(question,history)
            if service and call.args.get("service_id") in SERVICE_TERMS:
                call.args={**call.args,"service_id":service}
    return "support",calls


def live_text(result):
    if "error" in result:
        if result["status"]==404:
            return "Запрошенные данные недоступны для этой учётной записи."
        return result["error"]+"."
    if "draft" in result:
        d=result["draft"]
        return (f"Подготовлено предложение для сервиса {d['service_id']}, приоритет {d['priority']}.\n"
                f"Тема: {d['subject']}\nОписание: {d['description']}\n"
                "Для отправки подтвердите этот черновик отдельно.")
    if "ticket_id" in result:
        return f"Обращение {result['ticket_id']} «{result['subject']}». Статус: {result['status']}. {result['description']}"
    if "service_id" in result:
        incident=f" Инцидент {result['incident_id']}." if result["incident_id"] else ""
        return f"Сервис {result['service_id']} в регионе {result['region']}: {result['status']}. {result['description']}{incident}"
    if "plan" in result:
        return (f"Текущий тариф организации — {result['plan']}. Регион — {result['region']}. "
                f"Занято {result['storage_used_gib']} из {result['storage_limit_gib']} ГиБ.")
    raise ValueError("unrecognized_domain_result")


def numbers_in_policy(question, docs, account):
    """Only interpret an explicit, inclusive per-file limit; get the value from the selected version."""
    quantity=r"(\d+(?:[.,]\d+)?)\s*(МиБ|ГиБ)\b"
    sizes=re.findall(quantity,question,re.I)
    if len(sizes)!=1 or not re.search(r"файл|загруз|отправ",question,re.I):
        return None
    units={"миб":1,"гиб":1024}
    for doc in docs:
        text=doc["text"]
        if not re.search(r"размер одного файла",text,re.I) or "граница включается" not in text.lower():
            continue
        pairs=re.findall(r"([A-Za-z][\w-]*)\s*[—–:]\s*"+quantity,text,re.I)
        mentioned=[p for p in pairs if re.search(r"\b"+re.escape(p[0])+r"\b",question,re.I)]
        personal=re.search(r"\b(?:наш\w*|мой|моем|моём|моей|моему|меня|нас)\b",question,re.I)
        applicable=mentioned
        if account and (personal or not mentioned):
            applicable=[p for p in pairs if p[0].casefold()==account["plan"].casefold()]
        if len(applicable)!=1:
            continue
        plan,limit,unit=applicable[0]
        amount,asked_unit=sizes[0]
        def mib(value,label):
            return Decimal(value.replace(",","."))*units[label.lower()]
        fits=mib(amount,asked_unit)<=mib(limit,unit)
        verdict="проходит по лимиту размера" if fits else "превышает лимит"
        return f"По размеру одного файла {amount} {asked_unit} {verdict} тарифа {plan} ({limit} {unit}). [{doc['source']}]"
    return None


async def select_sources(question, docs, account, trace):
    catalog=[{**d,"number":i} for i,d in enumerate(docs,1)]
    context=fit("select",{"question":question,"history":[],"memory":[],"account":account,"evidence":catalog})
    by_number={d["number"]:d for d in context["evidence"]}
    schema={"type":"object","properties":{"sources":{"type":"array","items":{"type":"integer",
            "enum":list(by_number)}}},"required":["sources"],"additionalProperties":False}
    raw="".join([p async for p in generate("select",context,trace,response_schema=schema)])
    refs=json.loads(raw)["sources"]
    if not isinstance(refs,list) or any(type(n) is not int or n not in by_number for n in refs):
        raise ValueError("invalid_source_reference")
    selected=[by_number[n] for n in dict.fromkeys(refs)]
    trace.add("source_selection",sources=[d["source"] for d in selected])
    return selected


def interpret_excerpt(question, text, account):
    """Interpret explicit user-supplied operands using the units in the selected policy."""
    if "retry-after" in text.casefold() and "секунд" in text.casefold():
        delay=re.search(r"\bretry-after\s*[:=]\s*(\d{1,9})\b",question,re.I)
        if delay:
            return f"Подождите {delay[1]} секунд перед повтором запроса."
    # A tier table precedes the first period in the supplied policy format.
    header,_,table=text.partition(":")
    tiers=re.findall(r"([A-Za-z][\w-]*)\s*[—–]\s*(\d+)\s*([а-яё]*)",table.split(".")[0],re.I)
    named=[p for p in tiers if re.search(r"\b"+re.escape(p[0])+r"\b",question,re.I)]
    personal=re.search(r"\b(?:наш\w*|мой|моем|моём|моей|моему|меня|нас)\b",question,re.I)
    if account and (not named or personal):
        named=[p for p in tiers if p[0].casefold()==account["plan"].casefold()]
    if len(named)!=1:
        return ""
    plan,amount,unit=named[0]
    age=re.search(r"\b(\d+)\s*(?:день|дня|дней|суток)\s+назад\b",question,re.I)
    if age and unit.lower() in ("день","дня","дней","суток") and re.search(r"хран|срок",header,re.I):
        elapsed,limit=int(age[1]),int(amount)
        if elapsed==limit:
            return f"Прошло ровно {limit} дней. Чтобы проверить истечение срока, нужно точное время события."
        verdict="ещё не истёк" if elapsed<limit else "уже истёк"
        return f"Срок для {plan} {verdict}. Прошло {elapsed} дней при сроке {limit} дней."
    count=re.search(r"\bколичество\s+(?:последних\s+)?([а-яё]+)",header,re.I)
    if count and not unit:
        return f"Для тарифа {plan} — {amount} {count[1]}."
    return ""


async def cited_answer(question, docs, live, trace):
    account=next((r for r in live if "plan" in r),None)
    selected=await select_sources(question,docs,account,trace)
    if not selected:
        yield "В доступной документации нет ответа на этот вопрос."
        return
    comparison=numbers_in_policy(question,selected,account)
    compound=bool(re.search(r"\?.+\w|\bи\s+(?:как|что|когда|можно|сколько|почему|где|кто)|квот|свободн",question,re.I))
    if comparison:
        yield comparison
        if not compound:
            return
        yield "\n"
    if account:
        for doc in selected:
            exclusive=re.search(r"([A-Z][A-Za-z0-9 -]{1,40}) доступ(?:ен|на|но) только на ([A-Za-z][\w-]*)\.",doc["text"])
            if exclusive and set(exclusive[1].upper().split()) & set(re.findall(r"[A-Z0-9]+",question.upper())):
                feature,required=exclusive.groups()
                status="поддерживает" if account["plan"].casefold()==required.casefold() else "не поддерживает"
                yield f"Тариф {account['plan']} {status} {feature.strip()}. {exclusive[0]} [{doc['source']}]"
                terms=set(feature.upper().split())
                related=[d for d in selected if d!=doc and terms & set(re.findall(r"[A-Z0-9]+",d["text"].upper()))]
                if not related and not compound:
                    return
                yield "\n"
                break
    if CFG[trace.config]["policy_excerpts"]:
        trace.add("policy_excerpt",sources=[d["source"] for d in selected])
        for i,doc in enumerate(sorted(selected,key=lambda d:d["scope"]=="public")):
            prefix=interpret_excerpt(question,doc["text"],account)
            if i:
                yield "\n\n"
            if prefix:
                yield prefix+" "
            yield f"{doc['text']} [{doc['source']}]"
        return
    context={"question":question,"history":[],"memory":[],"account":account,"evidence":selected}
    # Emit citations from the evidence that actually survived the input budget.
    context=fit("answer",context)
    in_brackets=False
    async for piece in generate("answer",context,trace):
        visible=[]
        for char in piece:
            if char=="[":
                in_brackets=True
            elif in_brackets and char=="]":
                in_brackets=False
            elif not in_brackets:
                visible.append(char)
        if visible:
            yield "".join(visible)
    yield " "+" ".join(f"[{d['source']}]" for d in context["evidence"])
