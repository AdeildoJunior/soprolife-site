"""Metadados de integração. Pessoas, leads, reservas e tarefas são canônicos."""
from sqlalchemy import ForeignKey, ForeignKeyConstraint, JSON, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from ...models import ConnectConversation, EegExam, Lead, User


class CommercialBase(DeclarativeBase):
    pass


class CommercialLink(CommercialBase):
    __tablename__ = "connect_commercial_links"
    __table_args__ = (
        ForeignKeyConstraint(["conversation_id", "tenant"],
                             [ConnectConversation.__table__.c.id, ConnectConversation.__table__.c.tenant],
                             ondelete="CASCADE"),
    )

    conversation_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    lead_id: Mapped[str] = mapped_column(ForeignKey(Lead.__table__.c.id), nullable=False, unique=True)
    eeg_exam_id: Mapped[str | None] = mapped_column(ForeignKey(EegExam.__table__.c.id), unique=True)


class CommercialReceipt(CommercialBase):
    __tablename__ = "connect_commercial_receipts"

    conversation_id: Mapped[str] = mapped_column(
        ForeignKey(ConnectConversation.__table__.c.id, ondelete="CASCADE"), primary_key=True)
    key: Mapped[str] = mapped_column(String(36), primary_key=True)
    actor_id: Mapped[str] = mapped_column(ForeignKey(User.__table__.c.id), nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    result: Mapped[dict] = mapped_column(JSON, nullable=False)


def install_schema(engine):
    if engine.dialect.name != "postgresql":
        raise ValueError("commercial_requires_postgresql")
    CommercialBase.metadata.create_all(engine)
