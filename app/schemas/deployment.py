from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.db.models import DeploymentStatus


class FileChange(BaseModel):
    path: str
    additions: int
    deletions: int


class ConfigChange(BaseModel):
    key: str
    old: str
    new: str


class SchemaChange(BaseModel):
    event: str
    change: str
    from_version: str
    to_version: str


class DiffData(BaseModel):
    files_changed: list[FileChange] = Field(default_factory=list)
    config_changes: list[ConfigChange] = Field(default_factory=list)
    schema_changes: list[SchemaChange] = Field(default_factory=list)


class DeploymentDiffOut(DiffData):
    deployment_id: int
    service: str
    version: str
    previous_version: str | None
    deployed_at: datetime


class DeploymentCreate(BaseModel):
    service: str = Field(min_length=2, max_length=60)
    version: str = Field(min_length=2, max_length=30)
    deployed_at: datetime | None = Field(default=None, description="Defaults to now (UTC)")
    deployed_by: str = Field(min_length=2, max_length=80)
    status: DeploymentStatus = DeploymentStatus.SUCCESS
    summary: str = Field(min_length=2, max_length=255)
    changes: list[str] = Field(default_factory=list)
    diff: DiffData | None = Field(default=None, description="Optional structured diff")

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "service": "checkout",
                "version": "v2.15.0",
                "deployed_by": "release-bot",
                "summary": "Hotfix for order event format",
                "changes": ["Restored event field cart_id"],
            }
        }
    )


class DeploymentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    service: str
    version: str
    deployed_at: datetime
    deployed_by: str
    status: DeploymentStatus
    summary: str
    changes: list[str]
