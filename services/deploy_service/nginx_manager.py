from __future__ import annotations

import logging
import subprocess
from pathlib import Path

from . import config

logger = logging.getLogger(__name__)

VHOST_TEMPLATE = """\
server {{
    listen 80;
    server_name {fqdn};
    return 301 https://$host$request_uri;
}}

server {{
    listen 443 ssl;
    server_name {fqdn};

    ssl_certificate     {ssl_cert};
    ssl_certificate_key {ssl_key};

    location / {{
        proxy_pass http://127.0.0.1:{port};
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection 'upgrade';
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;
        proxy_read_timeout 300s;
        proxy_connect_timeout 10s;
    }}
}}
"""


def write_vhost(project_id: str, port: int) -> Path:
    """Write an nginx server block for {project_id}.{BASE_DOMAIN}:{port}."""
    if config.LOCAL_MODE:
        logger.debug("LOCAL_MODE: skipping nginx vhost write for %s (port %d)", project_id, port)
        return config.NGINX_VHOSTS_DIR / f"{project_id}.conf"
    fqdn = f"{project_id}.{config.BASE_DOMAIN}"
    conf_path = config.NGINX_VHOSTS_DIR / f"{project_id}.conf"
    config.NGINX_VHOSTS_DIR.mkdir(parents=True, exist_ok=True)
    conf_path.write_text(
        VHOST_TEMPLATE.format(fqdn=fqdn, port=port, ssl_cert=config.SSL_CERT, ssl_key=config.SSL_KEY),
        encoding="utf-8",
    )
    logger.info("Wrote nginx vhost: %s → port %d", conf_path, port)
    return conf_path


def remove_vhost(project_id: str) -> None:
    conf_path = config.NGINX_VHOSTS_DIR / f"{project_id}.conf"
    if conf_path.exists():
        conf_path.unlink()
        logger.info("Removed nginx vhost: %s", conf_path)


def reload_nginx() -> None:
    """Send reload signal to nginx."""
    if config.LOCAL_MODE:
        logger.debug("LOCAL_MODE: skipping nginx reload")
        return
    cmd = config.NGINX_RELOAD_CMD.split()
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    if result.returncode != 0:
        raise RuntimeError(f"nginx reload failed: {result.stderr.strip()}")
    logger.info("nginx reloaded successfully")
