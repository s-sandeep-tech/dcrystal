"""Cover visible supplier hierarchy and image-gallery UUID pagination."""
from alembic import op
import sqlalchemy as sa

revision = 'optimize_design_supplier_report'
down_revision = 'add_party_current_capacity'
branch_labels = None
depends_on = None

TABLE = 'design_variant_supplier_mapping_snapshots'
INDEXES = (
    ('ix_dvsm_visible_hierarchy', ['party', 'collection', 'section', 'design_uid'],
     ['status', 'average_delivery_days']),
    ('ix_dvsm_visible_party_design', ['party', 'design_uid'], ['design_no', 'design_name']),
)


def upgrade():
    connection = op.get_bind()
    if not sa.inspect(connection).has_table(TABLE):
        return
    if connection.dialect.name == 'postgresql':
        # PostgreSQL requires concurrent builds outside a transaction block.
        with op.get_context().autocommit_block():
            for name, columns, include in INDEXES:
                valid = connection.execute(sa.text('''
                    SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid
                    WHERE c.relname = :name AND i.indrelid = CAST(:table_name AS regclass)
                '''), {'name': name, 'table_name': TABLE}).scalar()
                if valid is False:
                    op.drop_index(name, table_name=TABLE, postgresql_concurrently=True)
                if valid is not True:
                    op.create_index(name, TABLE, columns, postgresql_include=include,
                                    postgresql_where=sa.text('status IS NULL OR status <> -10'),
                                    postgresql_concurrently=True)
            connection.execute(sa.text(f'ANALYZE {TABLE}'))
    else:
        existing = {index['name'] for index in sa.inspect(connection).get_indexes(TABLE)}
        for name, columns, _ in INDEXES:
            if name not in existing:
                op.create_index(name, TABLE, columns, sqlite_where=sa.text('status IS NULL OR status <> -10'))


def downgrade():
    if op.get_bind().dialect.name == 'postgresql':
        with op.get_context().autocommit_block():
            for name, _, _ in reversed(INDEXES):
                op.drop_index(name, table_name=TABLE, postgresql_concurrently=True, if_exists=True)
    else:
        for name, _, _ in reversed(INDEXES):
            op.drop_index(name, table_name=TABLE, if_exists=True)
