from datetime import datetime

from pydantic import BaseModel


class Totals(BaseModel):
    deployments: int
    logs: int
    payments: int
    orders: int
    events: int


class LatestDeployment(BaseModel):
    service: str
    version: str
    deployed_at: datetime
    summary: str


class ServiceErrorCount(BaseModel):
    service: str
    count: int


class SeriesPoint(BaseModel):
    bucket_start: datetime
    payments_captured: int
    orders_created: int
    events_dead_lettered: int


class Summary(BaseModel):
    as_of: datetime
    totals: Totals
    payments_by_status: dict[str, int]
    latest_deployment: LatestDeployment | None
    errors_since_latest_deployment: list[ServiceErrorCount]
    series: list[SeriesPoint]
