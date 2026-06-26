from __future__ import annotations

import os
from pathlib import Path


# --- Local dev mode: skip nginx, return localhost URLs ---
LOCAL_MODE = os.environ.get("DEPLOY_LOCAL_MODE", "false").lower() in {"1", "true", "yes", "on"}

# Host used for health checks after deploy.
# Inside Docker on Windows/Mac, use host.docker.internal to reach host-bound ports.
# On Linux prod, containers bind to 127.0.0.1 and are reachable directly.
_default_health_host = "host.docker.internal" if LOCAL_MODE else "127.0.0.1"
HEALTH_CHECK_HOST = os.environ.get("DEPLOY_HEALTH_CHECK_HOST", _default_health_host)

# --- Auth ---
SERVICE_TOKEN = os.environ.get("DEPLOY_SERVICE_TOKEN", "")

# --- Domain ---
BASE_DOMAIN = os.environ.get("DEPLOY_BASE_DOMAIN", "pulsetracker.ru")

# --- Filesystem ---
# /data is a Docker volume (deploy_data in compose). All persistent state lives here:
#   /data/secrets.db, /data/deploy_history.db, /data/similarity.db
#   /data/projects/port_registry.json
PROJECTS_DIR = Path(os.environ.get("DEPLOY_PROJECTS_DIR", "/data/projects"))
NGINX_VHOSTS_DIR = Path(os.environ.get("DEPLOY_NGINX_VHOSTS_DIR", "/data/nginx/vhosts"))

# --- Port allocation ---
PORT_RANGE_START = int(os.environ.get("DEPLOY_PORT_RANGE_START", "9000"))
PORT_RANGE_END = int(os.environ.get("DEPLOY_PORT_RANGE_END", "9999"))

# --- Docker registry ---
REGISTRY_URL = os.environ.get("DEPLOY_REGISTRY_URL", "registry.pulsetracker.ru")

# --- nginx ---
NGINX_RELOAD_CMD = os.environ.get("DEPLOY_NGINX_RELOAD_CMD", "nginx -s reload")

# --- SSL (wildcard cert via Let's Encrypt) ---
SSL_CERT = os.environ.get(
    "DEPLOY_SSL_CERT",
    "/etc/letsencrypt/live/pulsetracker.ru/fullchain.pem",
)
SSL_KEY = os.environ.get(
    "DEPLOY_SSL_KEY",
    "/etc/letsencrypt/live/pulsetracker.ru/privkey.pem",
)

# --- Env vars injected into every deployed container ---
# All containers connect to graph.pulsetracker.ru/mcp directly via graph_client
GRAPH_MCP_URL      = os.environ.get("GRAPH_MCP_URL",      "https://graph.pulsetracker.ru/mcp")
GRAPH_BEARER_TOKEN = os.environ.get("GRAPH_BEARER_TOKEN", "")
ANTHROPIC_API_KEY  = os.environ.get("ANTHROPIC_API_KEY",  "")
OPENAI_API_KEY     = os.environ.get("OPENAI_API_KEY",     "")

# --- Docker networking ---
# Deployed containers are isolated in per-project networks and connected to
# this shared network to reach Tool Proxy. Set to "" to disable network isolation.
PROXY_NETWORK = os.environ.get("DEPLOY_PROXY_NETWORK", "pultrekker-proxy")
