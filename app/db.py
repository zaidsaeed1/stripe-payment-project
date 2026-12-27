import os
from datetime import datetime, timezone
from dotenv import load_dotenv
from sqlalchemy import JSON, ForeignKey, create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column as col, sessionmaker

load_dotenv()
URL = os.getenv("DATABASE_URL") or "sqlite:///billing.db"
engine = create_engine(URL, connect_args={"check_same_thread": False} if URL.startswith("sqlite") else {})
Session = sessionmaker(engine, expire_on_commit=False)

def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)

class Base(DeclarativeBase): pass

class Customer(Base):
    __tablename__ = "customers"
    id: Mapped[int] = col(primary_key=True)
    name: Mapped[str]
    email: Mapped[str] = col(unique=True)
    type: Mapped[str] = col(default="individual")
    line1: Mapped[str]
    city: Mapped[str]
    postal_code: Mapped[str]
    country: Mapped[str]
    state: Mapped[str] = col(default="")
    tax_id: Mapped[str] = col(default="")
    tax_id_verified: Mapped[bool] = col(default=False)
    exemption_ref: Mapped[str] = col(default="")

class Subscription(Base):
    __tablename__ = "subscriptions"
    id: Mapped[int] = col(primary_key=True)
    customer_id: Mapped[int] = col(ForeignKey("customers.id"), unique=True)
    plan: Mapped[str] = col(default="free")
    interval: Mapped[str] = col(default="monthly")
    status: Mapped[str] = col(default="active")  # active | past_due | canceled
    anchor: Mapped[datetime | None]
    period_start: Mapped[datetime | None]
    period_end: Mapped[datetime | None]
    cancel_at_period_end: Mapped[bool] = col(default=False)
    pending_plan: Mapped[str | None]
    pending_interval: Mapped[str | None]

class Invoice(Base):
    __tablename__ = "invoices"
    id: Mapped[int] = col(primary_key=True)
    customer_id: Mapped[int] = col(ForeignKey("customers.id"), index=True)
    status: Mapped[str] = col(default="open")  # open | paid | void
    reason: Mapped[str]  # new | upgrade | cycle | renewal
    plan: Mapped[str]
    interval: Mapped[str]
    currency: Mapped[str] = col(default="usd")
    net: Mapped[int]
    tax: Mapped[int]
    total: Mapped[int]
    detail: Mapped[dict] = col(JSON)  # immutable customer + tax snapshot
    idempotency_key: Mapped[str | None] = col(unique=True)
    stripe_session_id: Mapped[str | None]
    created_at: Mapped[datetime] = col(default=now)
    paid_at: Mapped[datetime | None]

class Payment(Base):
    __tablename__ = "payments"
    id: Mapped[int] = col(primary_key=True)
    invoice_id: Mapped[int] = col(ForeignKey("invoices.id"), index=True)
    provider_ref: Mapped[str] = col(unique=True)
    status: Mapped[str]  # succeeded | failed | needs_refund
    amount: Mapped[int]
    reason: Mapped[str] = col(default="")
    created_at: Mapped[datetime] = col(default=now)

class WebhookEvent(Base):
    __tablename__ = "webhook_events"
    id: Mapped[str] = col(primary_key=True)
    type: Mapped[str]
    created_at: Mapped[datetime] = col(default=now)
