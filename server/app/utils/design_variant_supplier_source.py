"""Short, restartable source transactions for the supplier mapping snapshot."""
import logging
import pickle
import time

from psycopg2.extras import RealDictCursor

logger = logging.getLogger(__name__)

# Query only the granted view. Page distinct design UUIDs so multiple mappings
# with the same design_uid cannot be split or skipped at a batch boundary.
_BOUNDARY_QUERY = """
SELECT design_uid
FROM ext_view.vw_design_variant_supplier_mapping
ORDER BY design_uid DESC NULLS FIRST
LIMIT 1
"""

_KEYS_QUERY = """
SELECT DISTINCT design_uid
FROM ext_view.vw_design_variant_supplier_mapping
WHERE design_uid <= %(upper)s
{predicate}
ORDER BY design_uid
LIMIT %(limit)s
"""

_MAPPING_QUERY = """
SELECT make, collection, classification, division, "group", section, purity,
       party, status, make_owner, classification_owner, collection_owner,
       average_delivery_days, design_uid, design_no, design_name
FROM ext_view.vw_design_variant_supplier_mapping
WHERE design_uid >= %(first)s AND design_uid <= %(through)s
"""


def fetch_mapping_batches(connect, source_buffer, emit, batch_size=20_000, max_attempts=10):
    """Keep completed batches on transient failures; return output row count.

    Checkpoints live for this task invocation. Each page uses its own read-only
    repeatable-read transaction for up to batch_size designs. Output row counts
    may be larger because each design can have multiple supplier/variant mappings.
    All source reads use the view, including UUID boundaries. Each transaction
    sees its own source snapshot. The final local snapshot is published separately.
    """
    conn = None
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
                        if not initialized:
                            cursor.execute(_BOUNDARY_QUERY)
                            boundary = cursor.fetchone()
                            if boundary is None:
                                conn.commit()
                                return 0
                            upper = boundary[0]
                            if upper is None:
                                raise ValueError('Resumable mapping sync requires non-null design_uid values in the view')
                            initialized = True
                        predicate = '' if after is None else 'AND design_uid > %(after)s'
                        cursor.execute(_KEYS_QUERY.format(predicate=predicate),
                                       {'after': after, 'upper': upper, 'limit': batch_size})
                        keys = cursor.fetchall()
                    if not keys:
                        conn.commit()
                        return fetched
                    through = keys[-1][0]
                    page_count = 0
                    with conn.cursor(name='design_variant_supplier_mapping_batch', cursor_factory=RealDictCursor) as cursor:
                        cursor.execute(_MAPPING_QUERY, {'first': keys[0][0], 'through': through})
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
