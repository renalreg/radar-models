"""Move every id sequence in radar3 past the ids already in its table.
Revision ID: 05b9f9d3f16c
Revises: 6d974c4f7164
Create Date: 2026-11-30 11:49:15.481259

"""

import logging
from collections.abc import Sequence

from sqlalchemy import text

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "05b9f9d3f16c"
down_revision: str | Sequence[str] | None = "6d974c4f7164"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "radar3"

log = logging.getLogger("alembic.runtime.migration")

# every sequence in the schema with the column that owns it: serial and
# bigserial columns (deptype 'a') and identity columns (deptype 'i')
OWNED_SEQUENCES = text("""
    SELECT seq.relname AS sequence_name,
           tab.relname AS table_name,
           col.attname AS column_name
    FROM pg_class seq
    JOIN pg_namespace ns ON ns.oid = seq.relnamespace
    JOIN pg_depend dep
      ON dep.objid = seq.oid
     AND dep.classid = 'pg_class'::regclass
     AND dep.refclassid = 'pg_class'::regclass
     AND dep.deptype IN ('a', 'i')
    JOIN pg_class tab ON tab.oid = dep.refobjid
    JOIN pg_attribute col
      ON col.attrelid = tab.oid
     AND col.attnum = dep.refobjsubid
    WHERE seq.relkind = 'S'
      AND ns.nspname = :schema
    ORDER BY tab.relname, col.attname
""")


def upgrade() -> None:
    """Set each sequence's next value past the largest id in its column."""
    bind = op.get_bind()
    quote = bind.dialect.identifier_preparer.quote
    owned = bind.execute(OWNED_SEQUENCES, {"schema": SCHEMA}).all()
    if not owned:
        log.warning("no sequences found in schema %s; nothing to fix", SCHEMA)
        return

    moved = 0
    for sequence_name, table_name, column_name in owned:
        sequence = f"{quote(SCHEMA)}.{quote(sequence_name)}"
        table = f"{quote(SCHEMA)}.{quote(table_name)}"
        column = quote(column_name)
        before, after = bind.execute(
            text(f"""
            WITH current AS (
                SELECT CASE WHEN is_called THEN last_value + 1
                            ELSE last_value END AS next_value
                FROM {sequence}
            )
            SELECT current.next_value,
                   setval(
                       '{sequence}',
                       GREATEST(
                           (SELECT COALESCE(MAX({column}), 0) + 1 FROM {table}),
                           current.next_value
                       ),
                       false
                   )
            FROM current
        """)
        ).one()
        if after != before:
            moved += 1
            log.info("%s.%s: next id %s -> %s", table_name, column_name, before, after)
    log.info("checked %d sequences in %s, moved %d", len(owned), SCHEMA, moved)


def downgrade() -> None:
    """Leave the sequences where they are.

    Moving a sequence back could hand out ids that rows already use, so there
    is nothing safe to undo.
    """
