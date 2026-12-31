"""Optional OpenAI-compatible planning adapter. Called only after per-request consent."""
import os
import json
from urllib.parse import urlsplit
import requests


def endpoint():
    url = os.environ.get("NODAL_CLOUD_ENDPOINT")
    if not url or not os.environ.get("NODAL_CLOUD_TOKEN") or not os.environ.get("NODAL_CLOUD_MODEL"):
        return None
    address = urlsplit(url)
    if address.scheme != "https" or not address.hostname or address.username or address.password:
        raise ValueError("Cloud endpoint must use HTTPS")
    return url


def classify(text, commands):
    url = endpoint()
    if not url:
        raise ValueError("Cloud planner disabled")
    response = requests.post(url, headers={"Authorization": "Bearer " + os.environ["NODAL_CLOUD_TOKEN"]},
        json={"model": os.environ["NODAL_CLOUD_MODEL"], "messages": [
            {"role": "system", "content": "Return only a JSON list of matching keys or []. " + json.dumps(commands)},
            {"role": "user", "content": text}], "max_tokens": 64}, timeout=(3, 10), allow_redirects=False)
    if response.status_code != 200:
        raise ValueError("Cloud planner unavailable")
    return json.loads(response.json()["choices"][0]["message"]["content"])

