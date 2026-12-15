from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.deps import get_current_user, require_roles
from app.auth.schemas import ErrorResponse
from app.db.models import Deployment, Role, User
from app.db.session import get_db
from app.schemas.deployment import DeploymentCreate, DeploymentOut

router = APIRouter(prefix="/deployments", tags=["Deployments"])


@router.get(
    "",
    response_model=list[DeploymentOut],
    responses={401: {"model": ErrorResponse}},
    summary="List deployments, newest first",
)
def list_deployments(
    service: str | None = Query(None, description="Only releases of this service"),
    from_: datetime | None = Query(None, alias="from", description="Deployed at or after (UTC)"),
    to: datetime | None = Query(None, description="Deployed at or before (UTC)"),
    _: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    query = select(Deployment)
    if service:
        query = query.where(Deployment.service == service)
    if from_:
        query = query.where(Deployment.deployed_at >= from_)
    if to:
        query = query.where(Deployment.deployed_at <= to)
    return db.scalars(query.order_by(Deployment.deployed_at.desc(), Deployment.id.desc())).all()


@router.post(
    "",
    response_model=DeploymentOut,
    status_code=status.HTTP_201_CREATED,
    responses={
        401: {"model": ErrorResponse},
        403: {"model": ErrorResponse},
        409: {"model": ErrorResponse, "description": "Version already recorded for this service"},
    },
    summary="Record a deployment (ADMIN only, mimics a CI/CD webhook)",
)
def create_deployment(
    body: DeploymentCreate,
    _: User = Depends(require_roles(Role.ADMIN)),
    db: Session = Depends(get_db),
):
    exists = db.scalar(
        select(Deployment).where(Deployment.service == body.service, Deployment.version == body.version)
    )
    if exists:
        raise HTTPException(status.HTTP_409_CONFLICT, "Deployment version already recorded for this service")
    data = body.model_dump()
    data["deployed_at"] = data["deployed_at"] or datetime.now(timezone.utc).replace(tzinfo=None)
    deployment = Deployment(**data)
    db.add(deployment)
    db.commit()
    return deployment
