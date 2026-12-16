from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.connectors.base import Tool, ToolExecutionError
from app.db.models import Deployment
from app.schemas.deployment import DeploymentDiffOut, DeploymentOut


def list_deployments(
    db: Session,
    *,
    service: str | None = None,
    from_: datetime | None = None,
    to: datetime | None = None,
) -> list[Deployment]:
    query = select(Deployment)
    if service:
        query = query.where(Deployment.service == service)
    if from_:
        query = query.where(Deployment.deployed_at >= from_)
    if to:
        query = query.where(Deployment.deployed_at <= to)
    return list(db.scalars(query.order_by(Deployment.deployed_at.desc(), Deployment.id.desc())).all())


def get_deployment_diff(
    db: Session,
    *,
    deployment_id: int | None = None,
    service: str | None = None,
    version: str | None = None,
) -> DeploymentDiffOut:
    if deployment_id is not None:
        deployment = db.get(Deployment, deployment_id)
    else:
        deployment = db.scalar(select(Deployment).where(Deployment.service == service, Deployment.version == version))
    if not deployment:
        raise ToolExecutionError("Deployment not found")

    previous = db.scalar(
        select(Deployment)
        .where(Deployment.service == deployment.service, Deployment.deployed_at < deployment.deployed_at)
        .order_by(Deployment.deployed_at.desc())
        .limit(1)
    )
    diff = deployment.diff or {}
    return DeploymentDiffOut(
        deployment_id=deployment.id,
        service=deployment.service,
        version=deployment.version,
        previous_version=previous.version if previous else None,
        deployed_at=deployment.deployed_at,
        files_changed=diff.get("files_changed", []),
        config_changes=diff.get("config_changes", []),
        schema_changes=diff.get("schema_changes", []),
    )


class ListDeploymentsInput(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    service: str | None = Field(None, description="Only releases of this service, e.g. checkout")
    from_: datetime | None = Field(None, alias="from", description="Deployed at or after (UTC, ISO format)")
    to: datetime | None = Field(None, description="Deployed at or before (UTC, ISO format)")


class DeploymentList(BaseModel):
    items: list[DeploymentOut]


class GetDeploymentDiffInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    deployment_id: int | None = Field(None, description="Id of the deployment")
    service: str | None = Field(None, description="Service name; use together with version")
    version: str | None = Field(None, description="Release version, e.g. v2.14.0; use together with service")

    @model_validator(mode="after")
    def need_a_way_to_find_it(self):
        if self.deployment_id is None and not (self.service and self.version):
            raise ValueError("provide either deployment_id, or both service and version")
        return self


LIST_DEPLOYMENTS = Tool(
    name="list_deployments",
    description="List releases (newest first), optionally for one service or a time window. "
    "Use it to find what changed shortly before the problem started.",
    kind="read",
    input_model=ListDeploymentsInput,
    handler=lambda db, a: DeploymentList(items=list_deployments(db, service=a.service, from_=a.from_, to=a.to)),
    summarize=lambda r: f"{len(r['items'])} deployments",
)

GET_DEPLOYMENT_DIFF = Tool(
    name="get_deployment_diff",
    description="Show exactly what one release changed: files, configuration values and event schemas, "
    "plus the previous version. Use it to confirm or rule out a release as the cause.",
    kind="read",
    input_model=GetDeploymentDiffInput,
    handler=lambda db, a: get_deployment_diff(db, deployment_id=a.deployment_id, service=a.service, version=a.version),
    summarize=lambda r: (
        f"{r['service']} {r['version']}: {len(r['files_changed'])} files, "
        f"{len(r['config_changes'])} config, {len(r['schema_changes'])} schema changes"
    ),
)
