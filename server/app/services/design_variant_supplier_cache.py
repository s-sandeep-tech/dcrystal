"""Cache expensive supplier-report calculations by the committed snapshot stamp."""
import hashlib
import json
import logging
import time

from flask import has_request_context, request
from redis import Redis
from redis.exceptions import RedisError

from app.extensions import REDIS_HOST, REDIS_PORT, db
from app.models import DesignVariantSupplierMappingSnapshot as Snapshot
from app.utils.report_cache_lock import ReportCacheLock

logger = logging.getLogger(__name__)
client = Redis(host=REDIS_HOST, port=REDIS_PORT, decode_responses=True,
               socket_connect_timeout=0.3, socket_timeout=0.3)
CACHE_TTL = 3600


def snapshot_version():
    context = request.environ if has_request_context() else {}
    if 'dvsm.snapshot_version' not in context:
        # This sync replaces the entire table, stamping every row identically.
        # Use the primary-key index rather than MAX(updated_at) over 84 lakh rows.
        row = db.session.query(Snapshot.id, Snapshot.updated_at).order_by(Snapshot.id).first()
        context['dvsm.snapshot_version'] = f'{row.id}:{row.updated_at.isoformat()}' if row else None
    return context['dvsm.snapshot_version']


def cached_mapping_value(namespace, params, build, ttl=CACHE_TTL):
    context = request.environ if has_request_context() else {}
    if context.get('dvsm.cache_unavailable'):
        return build()
    version = snapshot_version()
    if version is None:
        return build()
    digest = hashlib.sha256(json.dumps(params, sort_keys=True).encode()).hexdigest()
    key = f'dv-supplier-mapping:v1:{version}:{namespace}:{digest}'
    lease = ReportCacheLock(client, key + ':lock', ttl=120)
    acquired = False
    try:
        try:
            value = client.get(key)
            if value is not None:
                return json.loads(value)
            acquired = lease.acquire()
            if not acquired:
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline:
                    time.sleep(0.05)
                    value = client.get(key)
                    if value is not None:
                        return json.loads(value)
        except (RedisError, ValueError, TypeError):
            context['dvsm.cache_unavailable'] = True
            logger.debug('Supplier report cache unavailable; using database', exc_info=True)
            return build()
        # Never publish an unlocked fallback over another worker's result.
        if not acquired:
            return build()
        data = build()
        try:
            lease.publish(key, json.dumps(data), ttl)
        except (RedisError, RuntimeError, TypeError, ValueError):
            logger.debug('Supplier report cache publication failed', exc_info=True)
        return data
    finally:
        if acquired:
            try:
                lease.release()
            except RedisError:
                logger.debug('Supplier report cache lock release failed', exc_info=True)
