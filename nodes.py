from datetime import datetime, timezone
from threading import Lock
from pydantic import BaseModel, Field
from fastapi import APIRouter, Depends
from security import authenticate_node

router = APIRouter()
nodes = {}
lock = Lock()

class NodeRegistration(BaseModel):
    hostname: str = Field(max_length=100)
    os: str = Field(max_length=200)
    cpu_cores: int = Field(gt=0, le=1024)
    ram_gb: float = Field(gt=0, le=10000)

@router.post("/nodes/register", dependencies=[Depends(authenticate_node)])
def register_node(node: NodeRegistration):
    data = node.model_dump()
    data["last_seen"] = datetime.now(timezone.utc).isoformat()
    with lock:
        nodes[node.hostname] = data
    return {"status": "registered", "node": data}

@router.get("/nodes")
def list_nodes():
    with lock:
        return {"total_nodes": len(nodes), "nodes": list(nodes.values())}



def refresh_agent():
    """Refresh the existing registry from the authenticated SSH transport."""
    from agent_link import request
    return register_node(NodeRegistration.model_validate(request("inventory")))


def device_health():
    """Collect live measurements through the pinned Agent connection."""
    from workspace_link import Channel
    channel = Channel()
    channel.connect()
    try:
        device = register_node(NodeRegistration.model_validate(channel.request("inventory")))["node"]
        health = channel.request("health")
        health.pop("revision", None)
        return {"protocol": 1, "device": device, "health": health, "rtt_ms": round(channel.last_ms, 2)}
    finally:
        channel.close()
