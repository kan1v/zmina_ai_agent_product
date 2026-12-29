"""Сайти серед документів і їхні сторінки, які ще читаємо."""

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

FILE_FAILURES = (
    "unsupported",
    "password",
    "broken",
    "no_text",
    "too_long",
    "too_heavy",
    "internal",
)
SITE_FAILURES = ("site_unavailable", "site_moved", "site_forbidden", "site_empty")


def upgrade() -> None:
    op.add_column("documents", sa.Column("url", sa.Text(), nullable=True))
    op.add_column("documents", sa.Column("pages", sa.Integer(), nullable=True))
    op.create_check_constraint(
        op.f("ck_documents_site_has_pages"), "documents", "(url IS NULL) = (pages IS NULL)"
    )
    _replace_failures(FILE_FAILURES + SITE_FAILURES, length=16)

    op.add_column("chunks", sa.Column("url", sa.Text(), nullable=True))

    op.create_table(
        "site_pages",
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("is_read", sa.Boolean(), nullable=False),
        sa.Column("text", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            name=op.f("fk_site_pages_document_id_documents"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name=op.f("fk_site_pages_tenant_id_tenants")
        ),
        sa.PrimaryKeyConstraint("document_id", "url", name=op.f("pk_site_pages")),
    )


def downgrade() -> None:
    op.drop_table("site_pages")
    # Без адреси сайт не відрізнити від файлу, тому сайти видаляємо разом із фрагментами.
    op.execute("DELETE FROM documents WHERE url IS NOT NULL")
    op.drop_column("chunks", "url")
    _replace_failures(FILE_FAILURES, length=11)
    op.drop_constraint(op.f("ck_documents_site_has_pages"), "documents")
    op.drop_column("documents", "pages")
    op.drop_column("documents", "url")


def _replace_failures(names: tuple[str, ...], *, length: int) -> None:
    op.drop_constraint(op.f("ck_documents_failure"), "documents")
    op.alter_column("documents", "failure", type_=sa.String(length))
    allowed = ", ".join(f"'{name}'" for name in names)
    op.create_check_constraint(op.f("ck_documents_failure"), "documents", f"failure IN ({allowed})")
