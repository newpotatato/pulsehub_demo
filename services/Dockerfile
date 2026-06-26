FROM docker:27-cli AS docker-cli

FROM python:3.12-slim

# Copy docker CLI so deploy-service can manage containers and run docker stats
COPY --from=docker-cli /usr/local/bin/docker /usr/local/bin/docker

WORKDIR /app

COPY pyproject.toml .
COPY deploy_service/ ./deploy_service/

RUN pip install --no-cache-dir .

# /data is a named volume (deploy_data) — persistent across restarts
# Contains: secrets.db, deploy_history.db, similarity.db, projects/port_registry.json
VOLUME ["/data"]

EXPOSE 8090

CMD ["uvicorn", "deploy_service.main:app", "--host", "0.0.0.0", "--port", "8090"]
