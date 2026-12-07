"""Short, restartable source transactions for the supplier mapping snapshot."""
import logging
import pickle
import time

from psycopg2 import sql
from psycopg2.extras import RealDictCursor

logger = logging.getLogger(__name__)

# Mirrors ext_view.vw_design_variant_supplier_mapping. Page design.uid BEFORE
# joins so every supplier/variant mapping for a design stays in the same batch.
_MAPPING_QUERY = """
WITH design_batch AS (
    SELECT * FROM {design}
    WHERE uid >= %(first)s AND uid <= %(through)s
), cte_make_owner AS (
    SELECT ai.ref_uid1 AS make_uid, iu2.name AS make_owner,
           ai.division_id, ai.group_category_id, ai.group_id, ai.division_based
    FROM {allocation_info} ai JOIN {identity_user} iu2 ON ai.ref_uid2 = iu2.uid
    WHERE ai.key = 'MakeOwner' AND %(as_of)s >= ai.from_date AND %(as_of)s <= ai.to_date
    GROUP BY ai.ref_uid1, iu2.name, ai.division_id, ai.group_category_id, ai.group_id, ai.division_based
), cte_classification_owner AS (
    SELECT ai.ref_uid1 AS classification_uid, iu2.name AS classification_owner,
           ai.division_id, ai.group_category_id, ai.group_id, ai.division_based
    FROM {allocation_info} ai JOIN {identity_user} iu2 ON ai.ref_uid2 = iu2.uid
    WHERE ai.key = 'ClassificationOwner' AND %(as_of)s >= ai.from_date AND %(as_of)s <= ai.to_date
    GROUP BY ai.ref_uid1, iu2.name, ai.division_id, ai.group_category_id, ai.group_id, ai.division_based
)
SELECT vhdd.make, vhdd.collection, vhdd.classification, vhdd.division,
       vhdd."group", vhdd.section,
       CASE WHEN p.standard_value = 0 THEN p.display_purity
            ELSE p.standard_value::integer::text END AS purity,
       s.name AS party, dvsm.status, cmo.make_owner, cco.classification_owner,
       iu.name AS collection_owner, cddc.party_order_days AS average_delivery_days,
       d.uid AS design_uid, d.design_no, d.design_name
FROM {design_variant_supplier_mapping} dvsm
JOIN design_batch d ON d.id = dvsm.design_id
    AND %(as_of_date)s >= d.active_from AND %(as_of_date)s <= d.active_to
    AND d.is_dummy_design = false AND d.is_new_arrival = false
JOIN {vw_hierarchy_definition_data} vhdd ON vhdd.id = d.hierarchy_definition_id
JOIN {hierarchy_master} hm ON hm.id = vhdd.master_id
JOIN {design_variant} dv ON dv.id = dvsm.variant_id
JOIN {purity} p ON p.id = dv.purity_id
JOIN {supplier} s ON s.id = dvsm.supplier_id
JOIN {collection_owner_config} coc ON coc.user_id = dvsm.user_id AND coc.is_primary = true
JOIN {identity_user} iu ON iu.id = coc.user_id
LEFT JOIN cte_make_owner cmo ON cmo.make_uid = vhdd.make_uid
    AND vhdd.division_id = cmo.division_id
    AND (vhdd.group_category_id = cmo.group_category_id OR cmo.group_category_id IS NULL)
    AND (vhdd.group_id = cmo.group_id OR cmo.group_id IS NULL) AND cmo.division_based = true
LEFT JOIN cte_classification_owner cco ON cco.classification_uid = vhdd.classification_uid
    AND vhdd.division_id = cco.division_id
    AND (vhdd.group_category_id = cco.group_category_id OR cco.group_category_id IS NULL)
    AND (vhdd.group_id = cco.group_id OR cco.group_id IS NULL) AND cco.division_based = true
LEFT JOIN {collection_delivery_days_config} cddc ON cddc.segment_detail_id = hm.segment_detail_id
    AND %(as_of)s >= cddc.from_date AND %(as_of)s <= cddc.to_date AND cddc.type = 1
"""


def _source_plan(cursor):
    """Page design.uid (exposed as design_uid); resolve join schemas from the view."""
    cursor.execute("""
        SELECT DISTINCT n.nspname, c.relname, c.oid
        FROM pg_rewrite r
        JOIN pg_depend dep ON dep.classid = 'pg_rewrite'::regclass AND dep.objid = r.oid
            AND dep.refclassid = 'pg_class'::regclass
        JOIN pg_class c ON c.oid = dep.refobjid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE r.ev_class = 'ext_view.vw_design_variant_supplier_mapping'::regclass
          AND c.oid <> r.ev_class
    """)
    relations = {
        'design_variant_supplier_mapping': sql.Identifier('crystal', 'design_variant_supplier_mapping'),
    }
    for schema, name, _oid in cursor.fetchall():
        if name == 'design_variant_supplier_mapping':
            continue
        if name in relations:
            raise RuntimeError(f'Ambiguous source relation: {name}')
        relations[name] = sql.Identifier(schema, name)
    key = sql.Identifier('uid')
    return relations['design'], key, sql.SQL(_MAPPING_QUERY).format(**relations)


def fetch_mapping_batches(connect, source_buffer, emit, batch_size=10000, max_attempts=10):
    """Keep completed batches on transient failures; return output row count.

    Checkpoints live for this task invocation. Each page uses its own read-only
    repeatable-read transaction for up to batch_size designs. Output row counts
    may be larger because each design can have multiple supplier/variant mappings.
    The final local snapshot is published separately.
    """
    conn = None
    plan = None
    initialized = False
    after = None
    fetched = 0
    batch_number = 1
    next_progress_log = time.monotonic() + 30
    try:
        while True:
            offset = source_buffer.tell()
            for attempt in range(1, max_attempts + 1):
                try:
                    if conn is None:
                        conn = connect()
                        conn.set_session(readonly=True, autocommit=False, isolation_level='REPEATABLE READ')
                    with conn.cursor() as cursor:
                        cursor.execute("SET LOCAL statement_timeout = '3min'")
                        if plan is None:
                            plan = _source_plan(cursor)
                        table, key, query = plan
                        if not initialized:
                            cursor.execute(sql.SQL(
                                'SELECT {key}, CURRENT_TIMESTAMP, CURRENT_DATE FROM {table} ORDER BY {key} DESC LIMIT 1'
                            ).format(key=key, table=table))
                            boundary = cursor.fetchone()
                            if boundary is None:
                                conn.commit()
                                return 0
                            upper, as_of, as_of_date = boundary
                            initialized = True
                        predicate = sql.SQL('') if after is None else sql.SQL(' AND {key} > %(after)s').format(key=key)
                        cursor.execute(sql.SQL(
                            'SELECT {key} FROM {table} WHERE {key} <= %(upper)s{predicate} ORDER BY {key} LIMIT %(limit)s'
                        ).format(key=key, table=table, predicate=predicate),
                            {'after': after, 'upper': upper, 'limit': batch_size})
                        keys = cursor.fetchall()
                    if not keys:
                        conn.commit()
                        return fetched
                    through = keys[-1][0]
                    page_count = 0
                    with conn.cursor(name='design_variant_supplier_mapping_batch', cursor_factory=RealDictCursor) as cursor:
                        cursor.execute(query, {'first': keys[0][0], 'through': through,
                                               'as_of': as_of, 'as_of_date': as_of_date})
                        while True:
                            rows = cursor.fetchmany(batch_size)
                            if not rows:
                                break
                            pickle.dump(rows, source_buffer, protocol=pickle.HIGHEST_PROTOCOL)
                            page_count += len(rows)
                    source_buffer.flush()
                    conn.commit()
                    # Advance only after the complete page has been buffered and
                    # its source transaction has ended successfully.
                    after = through
                    fetched += page_count
                    break
                except Exception as exc:
                    # Drop only this page, including any partial pickle records.
                    source_buffer.seek(offset)
                    source_buffer.truncate()
                    if conn is not None:
                        try:
                            conn.close()
                        except Exception:
                            logger.warning('Failed to close mapping source connection', exc_info=True)
                        conn = None
                    logger.exception('Design Variant Supplier Mapping: batch %s failed (attempt %s/%s), resuming after design_uid=%s',
                                     batch_number, attempt, max_attempts, after)
                    if attempt == max_attempts:
                        raise RuntimeError(
                            f'Batch {batch_number} failed after {max_attempts} attempts; '
                            f'last completed design_uid={after}: {exc}'
                        ) from exc
                    emit('processing', f'Batch {batch_number} attempt {attempt}/{max_attempts} failed; '
                         f'retrying in 5s from the last completed batch ({fetched:,} rows retained)...', 35)
                    time.sleep(5)
            logger.info('Design Variant Supplier Mapping: batch %s complete; design_uid checkpoint=%s, fetched=%s rows.',
                        batch_number, after, fetched)
            if time.monotonic() >= next_progress_log:
                emit('processing', f'Fetched {fetched:,} mapping rows ({batch_number:,} batches)...', 35)
                next_progress_log = time.monotonic() + 30
            batch_number += 1
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                logger.warning('Failed to close mapping source connection', exc_info=True)
