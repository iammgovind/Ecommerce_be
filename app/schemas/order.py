from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict

from app.db.models import OrderSource, OrderStatus


class OrderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    order_id: str
    payment_id: str
    cart_id: str
    customer_email: str
    total_amount: Decimal
    currency: str
    status: OrderStatus
    source: OrderSource
    created_at: datetime


class OrderPage(BaseModel):
    total: int
    total_amount: Decimal
    currency: str = "INR"
    limit: int
    offset: int
    items: list[OrderOut]
