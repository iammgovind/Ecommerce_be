from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict

from app.db.models import PaymentStatus


class PaymentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    payment_id: str
    cart_id: str
    customer_email: str
    amount: Decimal
    currency: str
    method: str
    status: PaymentStatus
    created_at: datetime
    refunded_at: datetime | None


class PaymentPage(BaseModel):
    total: int
    total_amount: Decimal
    currency: str = "INR"
    limit: int
    offset: int
    items: list[PaymentOut]
