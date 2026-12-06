"""Local UGK profile resolution. No network, logging, or model access."""
import base64
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

_KEYS = {"MCP_SERVER_URL", "MCP_AUTH_MODE", "MCP_ACCESS_TOKEN"}

@dataclass(frozen=True)
class LocalProfile:
    url: str = field(repr=False)
    mode: str
    authorization: str = field(repr=False)

def load_work_profile() -> LocalProfile:
    inherited = os.environ.get("DAIRY_UGK_PRIVATE_ACCESS")
    if inherited:
        values = json.loads(inherited)
        if not isinstance(values, dict) or set(values) != _KEYS or not all(isinstance(v, str) for v in values.values()):
            raise ValueError("invalid profile")
    else:
        env_file = Path(__file__).resolve().parent.parent / "AnalyticHarness" / ".env"
        values = {}
        for line in env_file.read_text(encoding="utf-8-sig").splitlines():
            name, sep, val = line.partition("=")
            if sep and name.strip() in _KEYS:
                values[name.strip()] = val.strip().strip("\"'")
    url = values.get("MCP_SERVER_URL", "")
    u = urlparse(url)
    if u.scheme != "https" or not u.hostname or u.username or u.password or u.path != "/UGK/hs/mcp" or u.query or u.fragment:
        raise ValueError("invalid profile")
    mode = values.get("MCP_AUTH_MODE", "").lower()
    token = values.get("MCP_ACCESS_TOKEN", "")
    if not token or "\r" in token or "\n" in token:
        raise ValueError("invalid profile")
    if mode == "bearer":
        authorization = token if token.lower().startswith("bearer ") else "Bearer " + token
    elif mode == "basic":
        if token.lower().startswith("basic "):
            authorization = token
        elif ":" in token:
            authorization = "Basic " + base64.b64encode(token.encode("utf-8")).decode("ascii")
        elif len(token) >= 8 and re.fullmatch(r"[A-Za-z0-9+/]+=*", token):
            authorization = "Basic " + token
        else:
            raise ValueError("invalid profile")
    else:
        raise ValueError("invalid profile")
    return LocalProfile(url, mode, authorization)

