"""Keep legacy participant keys, including removed opponents, without re-rating."""

import sqlalchemy as sa
from alembic import op

revision = "eb02dceb3821"
down_revision = "f4a7c2e9b6d1"


def upgrade():
    op.add_column("platform_evaluation", sa.Column("configurations", sa.JSON))
    op.add_column("battle", sa.Column("execution", sa.JSON))
    op.create_table(
        "skill_package_version",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("name", sa.String, nullable=False),
        sa.Column("owner_id", sa.String, sa.ForeignKey("user.id"), nullable=False),
        sa.Column("shared", sa.Boolean, nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("digest", sa.String, nullable=False),
        sa.Column("provenance", sa.JSON, nullable=False),
        sa.Column("manifest", sa.JSON, nullable=False),
        sa.Column("storage_key", sa.String, nullable=False),
        sa.Column("context_bytes", sa.Integer, nullable=False),
    )
    op.create_table(
        "arena_configuration",
        sa.Column(
            "arena_id",
            sa.UUID,
            sa.ForeignKey("arena_challenge.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("id", sa.String, sa.ForeignKey("arena_model.id"), primary_key=True),
        sa.Column("model_id", sa.String, nullable=False),
        sa.Column("package_id", sa.String, sa.ForeignKey("skill_package_version.id")),
        sa.Column("harness", sa.String, nullable=False),
        sa.Column("settings", sa.JSON),
    )
    op.execute("""
    INSERT INTO arena_configuration (arena_id,id,model_id,harness)
    SELECT p.arena_challenge_id,p.participant,p.participant,
      CASE WHEN COALESCE(CAST(c.skill_source AS TEXT),'null')='null'
           THEN 'legacy-baseline' ELSE 'legacy-skill' END
    FROM (
      SELECT arena_challenge_id,arena_model_id AS participant FROM arena_model_pool
      UNION SELECT arena_challenge_id,arena_model_id FROM arena_rating
      UNION SELECT arena_challenge_id,model_a FROM battle
      UNION SELECT arena_challenge_id,model_b FROM battle
    ) p JOIN arena_challenge c ON c.id=p.arena_challenge_id
    """)


def downgrade():
    if op.get_bind().scalar(
        sa.text(
            "SELECT count(*) FROM platform_evaluation WHERE COALESCE(CAST(configurations AS TEXT),'null') <> 'null'"
        )
    ):
        raise RuntimeError("Export drafts before rollback")
    if op.get_bind().scalar(
        sa.text(
            "SELECT count(*) FROM arena_configuration WHERE settings IS NOT NULL OR id <> model_id"
        )
    ) or op.get_bind().scalar(sa.text("SELECT count(*) FROM skill_package_version")):
        raise RuntimeError("Export configuration data before rollback")
    op.drop_table("arena_configuration")
    op.drop_table("skill_package_version")
    op.drop_column("battle", "execution")
    op.drop_column("platform_evaluation", "configurations")
