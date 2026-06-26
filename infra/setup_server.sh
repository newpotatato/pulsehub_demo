#!/bin/bash
# PulseHub server bootstrap for Ubuntu 22.04+
# Run as root: bash setup_server.sh [your-email]
# What it does:
#   1. Installs Docker (if missing)
#   2. Creates directory structure
#   3. Installs Loki Docker log driver plugin
#   4. Prepares ACME storage (Traefik gets the wildcard cert itself via reg.ru DNS-01 — see REGRU_* in .env)
#   5. Creates systemd service for auto-start
set -euo pipefail

EMAIL="${1:-admin@pulsetracker.ru}"
DOMAIN="pulsetracker.ru"
PULTREKKER_DIR="/opt/pultrekker"

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; NC='\033[0m'
ok()   { echo -e "${GREEN}  [OK]${NC} $1"; }
warn() { echo -e "${YELLOW}  [WARN]${NC} $1"; }
fail() { echo -e "${RED}  [FAIL]${NC} $1"; exit 1; }
step() { echo -e "\n${GREEN}==>${NC} $1"; }

[[ $EUID -eq 0 ]] || fail "Run as root: sudo bash setup_server.sh"

step "Checking system"
apt-get update -qq
apt-get install -y -qq ca-certificates curl gnupg lsb-release jq

# -- Docker ------------------------------------------------------------------
step "Installing Docker"
if ! command -v docker &>/dev/null; then
    install -m 0755 -d /etc/apt/keyrings
    curl -fsSL https://download.docker.com/linux/ubuntu/gpg \
        | gpg --dearmor -o /etc/apt/keyrings/docker.gpg
    chmod a+r /etc/apt/keyrings/docker.gpg
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] \
        https://download.docker.com/linux/ubuntu $(lsb_release -cs) stable" \
        | tee /etc/apt/sources.list.d/docker.list
    apt-get update -qq
    apt-get install -y -qq docker-ce docker-ce-cli containerd.io docker-compose-plugin
    systemctl enable --now docker
    ok "Docker installed"
else
    ok "Docker already installed ($(docker --version))"
fi

# -- Docker Compose plugin ---------------------------------------------------
if ! docker compose version &>/dev/null; then
    apt-get install -y -qq docker-compose-plugin
    ok "Docker Compose plugin installed"
else
    ok "Docker Compose already available ($(docker compose version --short))"
fi

# -- Loki Docker log driver --------------------------------------------------
step "Installing Grafana Loki Docker log driver"
if ! docker plugin ls | grep -q loki; then
    docker plugin install grafana/loki-docker-driver:3.0.0 \
        --alias loki --grant-all-permissions
    ok "Loki log driver installed"
else
    ok "Loki log driver already installed"
fi

# -- Directory structure -----------------------------------------------------
step "Creating directory structure"
mkdir -p "${PULTREKKER_DIR}"/{data,data/projects,acme,infra,scripts}
chmod 700 "${PULTREKKER_DIR}/data"      # secrets inside
ok "Directories created at ${PULTREKKER_DIR}"

# -- Copy project files ------------------------------------------------------
step "Copying infra files"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cp -r "${SCRIPT_DIR}"/* "${PULTREKKER_DIR}/infra/"
ok "Infra files copied to ${PULTREKKER_DIR}/infra/"

# -- acme.json (Let's Encrypt) -----------------------------------------------
step "Preparing ACME certificate storage"
touch "${PULTREKKER_DIR}/acme/acme.json"
chmod 600 "${PULTREKKER_DIR}/acme/acme.json"

# -- SSL wildcard certificate ------------------------------------------------
# Traefik gets *.${DOMAIN} itself on first start, via DNS-01 against the reg.ru
# API (no certbot, no manual TXT records, renews automatically). This needs:
#   1. DNS already pointing at this server:
SERVER_IP=$(curl -s ifconfig.me 2>/dev/null || curl -s icanhazip.com 2>/dev/null || echo "?")
echo ""
echo "  Make sure DNS records exist:"
echo "    ${DOMAIN}     A  ${SERVER_IP}"
echo "    *.${DOMAIN}   A  ${SERVER_IP}"
echo ""
#   2. REGRU_USERNAME / REGRU_PASSWORD filled in ${PULTREKKER_DIR}/infra/.env —
#      reg.ru: Личный кабинет -> Аккаунт -> Партнёрские настройки -> REG.API,
#      включить API-доступ, задать API-пароль, добавить IP этого сервера
#      (${SERVER_IP}) в список разрешённых.
echo "  And REGRU_USERNAME / REGRU_PASSWORD are filled in .env (see below) with"
echo "  this server's IP (${SERVER_IP}) whitelisted in reg.ru API settings."

# -- .env file ---------------------------------------------------------------
step "Environment configuration"
ENV_FILE="${PULTREKKER_DIR}/infra/.env"
if [[ -f "${ENV_FILE}" ]]; then
    ok ".env already exists — not overwriting"
else
    python3 -c "import secrets; print(secrets.token_hex(16))" > /tmp/_rnd
    RND=$(cat /tmp/_rnd); rm /tmp/_rnd

    cat > "${ENV_FILE}" << EOF
# PulseHub production environment — fill in all values before starting
PULSE_KEY_READ=$(python3 -c "import secrets; print(secrets.token_hex(16))")
PULSE_KEY_DEPLOY=$(python3 -c "import secrets; print(secrets.token_hex(16))")
REGISTRY_USER=pulse
REGISTRY_PASSWORD=$(python3 -c "import secrets; print(secrets.token_hex(16))")
GRAPH_BEARER_TOKEN=
ANTHROPIC_API_KEY=
OPENAI_API_KEY=
GEMINI_API_KEY=
MISTRAL_API_KEY=
# JWT secret for HMAC-SHA256 signature verification (optional but recommended in prod)
PULSE_JWT_SECRET=$(python3 -c "import secrets; print(secrets.token_hex(32))")
# Grafana admin
GRAFANA_ADMIN_USER=admin
GRAFANA_ADMIN_PASSWORD=$(python3 -c "import secrets; print(secrets.token_hex(12))")
# Let's Encrypt email
ACME_EMAIL=${EMAIL}
# reg.ru API — для wildcard-сертификата через DNS-01 (Личный кабинет -> Аккаунт ->
# Партнёрские настройки -> REG.API). Без них Traefik не сможет получить сертификат.
REGRU_USERNAME=
REGRU_PASSWORD=
EOF
    chmod 600 "${ENV_FILE}"
    ok ".env generated at ${ENV_FILE} — fill in API keys before starting"
fi

# -- Generate htpasswd for registry ------------------------------------------
step "Registry credentials"
source "${ENV_FILE}"
python3 "${SCRIPT_DIR}/../scripts/gen_htpasswd.py" "${ENV_FILE}" \
    "${PULTREKKER_DIR}/infra/auth/htpasswd" 2>/dev/null || \
    warn "gen_htpasswd.py failed — generate registry auth manually"

# -- Systemd service ---------------------------------------------------------
step "Systemd service"
cat > /etc/systemd/system/pulsehub.service << 'EOF'
[Unit]
Description=PulseHub AI Agent Platform
After=docker.service network-online.target
Requires=docker.service

[Service]
Type=oneshot
RemainAfterExit=yes
WorkingDirectory=/opt/pultrekker/infra
ExecStart=/usr/bin/docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --remove-orphans
ExecStop=/usr/bin/docker compose -f docker-compose.yml -f docker-compose.prod.yml down
TimeoutStartSec=300

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable pulsehub
ok "systemd service 'pulsehub' enabled (auto-start on boot)"

# -- Summary -----------------------------------------------------------------
step "Setup complete"
echo ""
echo "  Next steps:"
echo "  1. Fill in API keys in ${ENV_FILE}"
echo "  2. Start PulseHub:"
echo "       systemctl start pulsehub"
echo "     or manually:"
echo "       cd ${PULTREKKER_DIR}/infra"
echo "       docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d"
echo ""
echo "  Services after start:"
echo "    Traefik dashboard: https://traefik.${DOMAIN} (if configured)"
echo "    Grafana:           https://grafana.${DOMAIN}"
echo "    Deploy API:        internal (127.0.0.1:8090)"
echo ""
echo "  Install MCP adapter on your dev machine:"
echo "    pip install -e ./services/mcp_adapter"
echo "    Fill in .mcp.json with PULSE_DEPLOY_SERVICE_URL=https://api.${DOMAIN}"
