from sqlalchemy import (
    Column, Integer, BigInteger, String, Text,
    Boolean, DateTime, UniqueConstraint,
    ForeignKeyConstraint
)
from sqlalchemy.orm import declarative_base
from sqlalchemy.types import JSON


Base = declarative_base()


class Post(Base):
    __tablename__ = "posts"

    __table_args__ = (
        UniqueConstraint(
            "channel_id",
            "post_id",
            name="uq_channel_post"
        ),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)

    post_id = Column(BigInteger, nullable=False)
    channel_id = Column(BigInteger, nullable=False)
    channel_username = Column(String(255))
    channel_category = Column(String(100))

    publication_date = Column(DateTime(timezone=True))
    text = Column(Text)

    text_length = Column(Integer)
    word_count = Column(Integer)

    media_type = Column(String(50))
    media_count = Column(Integer)

    has_link = Column(Boolean)
    link_count = Column(Integer)

    hashtags = Column(JSON)
    mentions = Column(JSON)

    is_forwarded = Column(Boolean)
    original_channel = Column(String(255))

    is_edited = Column(Boolean)
    last_edit_date = Column(DateTime(timezone=True))


class PostSnapshot(Base):
    __tablename__ = "post_snapshots"

    __table_args__ = (
        UniqueConstraint(
            "channel_id",
            "post_id",
            "schedule_hour",
            name="uq_channel_post_snapshot"
        ),
        ForeignKeyConstraint(
            ["channel_id", "post_id"],
            ["posts.channel_id", "posts.post_id"],
            name="fk_snapshot_post"
        ),
    )

    snapshot_id = Column(
        Integer,
        primary_key=True,
        autoincrement=True
    )

    channel_id = Column(BigInteger, nullable=False)
    post_id = Column(BigInteger, nullable=False)

    schedule_hour = Column(
        Integer,
        nullable=False,
        default=0
    )

    collected_at = Column(DateTime(timezone=True))

    hours_since_publication = Column(Integer)

    views = Column(BigInteger)
    forwards = Column(BigInteger)
    replies = Column(BigInteger)
    total_reactions = Column(Integer)

    reaction_breakdown = Column(JSON)