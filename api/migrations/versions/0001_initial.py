"""create videos and renditions

Revision ID: 0001
Revises:
Create Date: 2026-12-05
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

STATUSES = ("CREATED", "UPLOADED", "PROCESSING", "READY", "FAILED")


def upgrade() -> None:
    video_status = postgresql.ENUM(*STATUSES, name="video_status", create_type=False)
    rendition_status = postgresql.ENUM(*STATUSES, name="rendition_status", create_type=False)
    video_status.create(op.get_bind(), checkfirst=True)
    rendition_status.create(op.get_bind(), checkfirst=True)

    op.create_table(
        "videos",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("status", video_status, nullable=False, server_default="CREATED"),
        sa.Column("source_key", sa.String(512), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("duration_s", sa.Float(), nullable=True),
        sa.Column("width", sa.Integer(), nullable=True),
        sa.Column("height", sa.Integer(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_videos_created_at", "videos", ["created_at"])

    op.create_table(
        "renditions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("video_id", sa.Uuid(), sa.ForeignKey("videos.id", ondelete="CASCADE"), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("video_bitrate", sa.Integer(), nullable=False),
        sa.Column("playlist_key", sa.String(512), nullable=True),
        sa.Column("status", rendition_status, nullable=False, server_default="CREATED"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("encode_seconds", sa.Float(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.UniqueConstraint("video_id", "height", name="uq_renditions_video_height"),
    )
    op.create_index("ix_renditions_video_id", "renditions", ["video_id"])


def downgrade() -> None:
    op.drop_table("renditions")
    op.drop_table("videos")
    op.execute("DROP TYPE IF EXISTS rendition_status")
    op.execute("DROP TYPE IF EXISTS video_status")
