from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Key = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_.:-]{1,120}$")]
Short = Annotated[str, StringConstraints(strip_whitespace=True,min_length=1,max_length=220)]
Text = Annotated[str, StringConstraints(strip_whitespace=True,min_length=1,max_length=900)]
Service = Literal["upload","search","auth"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Empty(Strict):
    pass


class Message(Strict):
    dialog: Key
    text: Text
    idempotency_key: Key


class Fact(Strict):
    value: Text


class Confirm(Strict):
    idempotency_key: Key


class Search(Strict):
    query: Short


class Status(Strict):
    service_id: Service


class TicketId(Strict):
    ticket_id: Annotated[str,StringConstraints(pattern=r"^T[A-Za-z0-9-]{1,50}$")]


class Draft(Status):
    subject: Short
    description: Text
    priority: Literal["P1","P2","P3"]


class Account(Strict):
    tenant_id: str
    name: str
    region: str
    plan: str
    storage_used_gib: int
    storage_limit_gib: int


class ServiceStatus(Status):
    region: str
    status: Literal["operational","degraded","outage"]
    incident_id: str | None
    description: str


class Ticket(Draft,TicketId):
    user_id: str
    tenant_id: str
    status: str


class Call(Strict):
    name: str
    args: dict


class Plan(Strict):
    intent: Literal["support","recall","greeting"] = "support"
    calls: list[Call] = Field(max_length=12)


INPUTS = {"search_knowledge":Search,"get_account":Empty,"get_service_status":Status,
          "get_ticket":TicketId,"prepare_ticket":Draft}


def plan_schema():
    variants=[]
    for name,model in INPUTS.items():
        schema=model.model_json_schema()
        variants.append({"type":"object","properties":{"name":{"const":name},"args":schema},
                         "required":["name","args"],"additionalProperties":False})
    return {"type":"object","properties":{"intent":{"enum":["support","recall","greeting"]},
            "calls":{"type":"array","items":{"anyOf":variants}}},
            "required":["intent","calls"],"additionalProperties":False}
