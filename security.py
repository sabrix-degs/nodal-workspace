import secrets
from pathlib import Path
from fastapi import Header, HTTPException

from installation import ROOT
KEY_PATH = ROOT / "config" / "node.key"
NODE_KEY = KEY_PATH.read_text().strip()

def authenticate_node(
    x_node_key: str = Header(default="")
):
    if not secrets.compare_digest(
        x_node_key.encode(), NODE_KEY.encode()
    ):
        raise HTTPException(
            status_code=401,
            detail="Unauthorized NODAL node"
        )
    return True
