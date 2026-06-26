from __future__ import annotations

from pydantic import BaseModel, Field


class CreateDomainRequest(BaseModel):
    project_id: str = Field(..., pattern=r"^[a-z0-9][a-z0-9\-]{1,62}[a-z0-9]$")
    image: str
    port: int = Field(default=8000, ge=1, le=65535)


class PushRequest(BaseModel):
    project_id: str
    image_tag: str


class UpdateRequest(BaseModel):
    project_id: str
    image_tag: str


class SecretSetRequest(BaseModel):
    key: str
    value: str


class DeployResponse(BaseModel):
    project_id: str
    url: str
    status: str
    image: str = ""
    port: int = 0
    message: str = ""
    active_slot: str = ""
