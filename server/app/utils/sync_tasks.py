import psycopg2
from .composition_source import composition_source_rows, CompositionSourceError
from .design_variant_supplier_source import fetch_mapping_batches
from .cache_utils import clear_report_cache
from psycopg2 import sql
from psycopg2.extras import RealDictCursor
from typing import Dict, Any
from sqlalchemy import text
from ..extensions import db, socketio, redis_client
from ..models.snapshots import (
    OwnerWiseOrderSummarySnapshot, 
    PartyProcessAgeingSnapshot,
    OutstandingPurchaseOrderStatusSnapshot,
    StageLevelDelaySnapshot,
    OrderDelayTrackingSnapshot,
    PendingAcceptanceSnapshot,
    RejectedWeightSnapshot,
    ShowroomWiseOrderSummarySnapshot,
    ProvisionStockRawSnapshot,
    ProvisionStockRawStaging,
    HallmarkingDelayedSnapshot,
    QCDelayedSnapshot,
    OrderProcessingPendingSnapshot,
    HMCompletedReturnSnapshot,
    SupplierHMIssueSnapshot,
    HMReturnQCIssueSnapshot,
    SupplierQCIssueReceiptPendingSnapshot,
    QCCompletedInvoicePendingSnapshot,
    QCCompletedInvoiceRequestPendingSnapshot,
    InvoiceCompletedPendingDeliverSnapshot,
    BranchAuthoritySnapshot,
    HMReceiptCompletedHMPendingSnapshot,
    HMCompletedReturnPendingSnapshot,
    HallmarkingDelayManagementSnapshot,
    SupplierHMIssueReceiptPendingSnapshot,
    QCDelayManagementSnapshot,
    QCReceiptCompletedQCPendingSnapshot,
    PartyDelayManagementSnapshot,
    PartyDelayManagementFeedback,
    PartyAcceptPendingSnapshot,
    PartyProcessPendingSnapshot,
    PartyBarcodePendingSnapshot,
    PartyBarcodeCompletedBISRequestPendingSnapshot,
    PartyBISRequestCompletedHMIssuePendingSnapshot,
    PartyHMReceiptCompletedQCIssuePendingSnapshot,
    PartyInvoiceGeneratedInvoiceApprovePendingSnapshot,
    PartyInvoiceApprovedNotSynchedToMuzirisSnapshot,
    OrderFulfillmentValueAgingMatrixSnapshot,
    PendingOrderDetailsSnapshot,
    ActiveOrderDetailsSnapshot,
    SizeLevelNIPBarcodeSnapshot,
    SizeLevelNIPBarcodeStaging,
    CollectionWiseAverageDeliveryDaysSnapshot,
    PartyDesignAverageDeliveryDaysSnapshot,
    PartyOrderAcceptCancelDeliverySnapshot,
    PartyDesignLocationAllocationSnapshot,
    PartyOrderCancellationSnapshot,
    PartyMcStoneValueAllocationSnapshot,
    PartyHallmarkPassFailSnapshot,
    PartyRoWiseDeliverySnapshot,
    PartyOrderLifecycleSnapshot,
    PartyQcPassFailSnapshot,
    LocationWiseOldGoldSettlementTransferSnapshot,
    WeeklyDeliveryOrderSummarySnapshot,
    PartyMakeCapacityDetailsSnapshot,
    DesignVariantSupplierMappingSnapshot
)
from ..models.sales_stock_composition_analysis import SalesStockCompositionAnalysisSnapshot
from ..models.customer_order_fulfilment_summary import CustomerOrderFulfilmentSummarySnapshot

from flask import current_app
import os
import time
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import json
import pickle
import tempfile
import logging
import threading
import queue
import traceback
from contextvars import ContextVar

logger = logging.getLogger(__name__)
_retrying_sync_type = ContextVar('retrying_sync_type', default=None)

def emit_sync_update(status, message, progress=0, data_type=None, metadata=None):
    """Utility to emit real-time updates via SocketIO and Redis bridge."""
    if status == 'error' and data_type is not None and _retrying_sync_type.get() == data_type:
        status = 'processing'
    payload = {
        'status': status,
        'message': message,
        'progress': progress,
        'type': data_type
    }
    if metadata:
        payload.update(metadata)
    # 1. Emit via Flask-SocketIO (for consistency)
    socketio.emit('sync_update', payload)
    
    # 2. Publish to Redis for Node.js socket server
    try:
        redis_client.publish('sync_updates', json.dumps(payload))
        
        # 3. Global notification for all users on terminal sync states
        if status in ('success', 'error'):
            sync_name = data_type.replace('_', ' ').capitalize() if data_type else "Data"
        if status == 'success':
            global_payload = {
                "title": f"Sync Successful: {sync_name}",
                "message": f"The {sync_name} synchronization has completed successfully.",
                "type": "success",
                "icon": "sync"
            }
            redis_client.publish('global_notifications', json.dumps(global_payload))
        elif status == 'error':
            global_payload = {
                "title": f"Sync Failed: {sync_name}",
                "message": message,
                "type": "error",
                "icon": "error"
            }
            redis_client.publish('global_notifications', json.dumps(global_payload))
    except Exception as e:
        logger.error(f"Failed to publish sync update to Redis: {e}")

def run_sync_with_retry(task, data_type):
    """Retry a queue task without publishing terminal errors between attempts."""
    max_attempts = 3
    for attempt in range(1, max_attempts + 1):
        token = _retrying_sync_type.set(data_type)
        try:
            result = task()
            if isinstance(result, dict) and result.get('status') == 'success':
                return result
            error = result.get('message', 'Unknown sync error') if isinstance(result, dict) else 'No sync result'
        except Exception as exc:
            error = str(exc)
        finally:
            _retrying_sync_type.reset(token)
        db.session.rollback()
        logger.warning('%s attempt %s/%s failed: %s', data_type, attempt, max_attempts, error)
        if attempt == max_attempts:
            message = f'Sync failed after {max_attempts} attempts: {error}'
            emit_sync_update('error', message, 0, data_type)
            return {'status': 'error', 'message': message}
        emit_sync_update(
            'processing',
            f'Sync failed: {error}. Retrying in 5s (Attempt {attempt + 1}/{max_attempts})...',
            0, data_type,
        )
        time.sleep(5)


def emit_combined_sync_update(status, message, progress, task_type, progress_range=(0, 100), is_subtask=False):
    """
    Helper to emit updates for sub-tasks within a combined task.
    If is_subtask is True, it converts 'success' status to 'processing' and scales progress.
    """
    # Scale progress
    scaled_progress = progress_range[0] + (progress * (progress_range[1] - progress_range[0]) / 100)
    
    # Override status if it's a sub-task and it's 'success'
    effective_status = status
    if is_subtask and status == 'success':
        effective_status = 'processing'
        
    emit_sync_update(effective_status, message, int(scaled_progress), task_type)

def get_external_db_connection():
    """Establishes a connection to the external Azure PostgreSQL database."""
    host = "crystal-replica1.kalyanjewellers.company"
    
    try:
        conn = psycopg2.connect(
            host=host,
            database="crystal",
            user="repo_user_ext",
            password="KjPGReportUserAz@26",
            port=5432,
            sslmode="require",
            connect_timeout=60, # Increased from 10
            keepalives=1,
            keepalives_idle=30,
            keepalives_interval=10,
            keepalives_count=5
        )
        return conn
    except Exception as e:
        logger.error(f"Failed to connect to external DB: {str(e)}")
        raise e

def _connect_kjch(database):
    """Establishes a connection to the external KJCH database."""
    host = "kj-az1-prod1-dexcd-psql-db1.postgres.database.azure.com"
    
    try:
        conn = psycopg2.connect(
            host=host,
            database=database,
            user="reportuser",
            password="rEp@eP@mU@20_78",
            port=5432,
            sslmode="require",
            connect_timeout=60,
            keepalives=1,
            keepalives_idle=30,
            keepalives_interval=10,
            keepalives_count=5
        )
        return conn
    except Exception as e:
        logger.error(f"Failed to connect to KJCH DB: {str(e)}")
        raise e


def get_kjch_db_connection():
    return _connect_kjch("KJCHPilotDB")


def get_kjch_db_external_connection():
    return _connect_kjch("extenaldatadb")


def sync_owner_wise_data_task(
    task_type_override=None, progress_range=(0, 100), is_subtask=False, *, batch_size=2_000,
) -> Dict[str, Any]:
    conn = None
    TASK_TYPE = task_type_override or 'owner_wise'
    
    def emit(status, message, progress):
        emit_combined_sync_update(status, message, progress, TASK_TYPE, progress_range, is_subtask)

    try:
        emit('processing', 'Starting Owner Wise Order Summary Sync...', 5)
        conn = get_external_db_connection()
        conn.set_session(readonly=True, autocommit=False)
        with conn.cursor() as settings_cursor:
            settings_cursor.execute("SET LOCAL statement_timeout = '3min'")
        
        emit('processing', 'Fetching data from Azure PostgreSQL...', 20)
        query = "SELECT * FROM ext_view.vw_ownership_wise_order_summary_with_order_type_provision_type"
        
        start_time = time.monotonic()
        loaded = 0
        with conn.cursor(name='owner_order_summary_sync', cursor_factory=RealDictCursor) as cur:
            cur.execute(query)
            rows = cur.fetchmany(batch_size)

            db.session.execute(text("SET LOCAL lock_timeout = '15s'"))
            db.session.execute(text("SET LOCAL statement_timeout = '3min'"))
            db.session.execute(text(
                f'LOCK TABLE {OwnerWiseOrderSummarySnapshot.__tablename__} IN SHARE ROW EXCLUSIVE MODE'
            ))
            db.session.query(OwnerWiseOrderSummarySnapshot).delete(synchronize_session=False)
            logger.info('Owner Wise Order Summary: loading local snapshot in batches.')
            emit('processing', 'Updating the local snapshot in batches...', 50)
            next_progress_log = time.monotonic() + 30

            while rows:
                new_records = []
                for row in rows:
                    new_records.append({
                        'supplier': row.get('supplier'),
                        'batch': row.get('batch'),
                        'division': row.get('division'),
                        'group_name': row.get('group'),
                        'purity': row.get('purity'),
                        'classification': row.get('classification'),
                        'make': row.get('make'),
                        'collection': row.get('collection'),
                        'order_request_type': row.get('order_request_type'),
                        'order_type': row.get('order_type'),
                        'order_date': row.get('order_date'),
                        'order_ro': row.get('order_ro'),
                        'provision_type': row.get('provision_type'),
                        'branch_provision_type': row.get('branch_provision_type'),
                        'branch_type': row.get('branch_type') or '',
                        'customer_order_type': row.get('customer_order_type') or '',
                        'is_discount_party': row.get('is_discount_party') or '',
                        'classification_owner': row.get('classification_owner'),
                        'collection_owner': row.get('collection_owner'),
                        'make_owner': row.get('make_owner'),
                        'collection_owner_emp_code': row.get('collection_owner_emp_code'),
                        'make_owner_emp_code': row.get('make_owner_emp_code'),
                        'ordered_pcs': row.get('order_qty'),
                        'ordered_wt': row.get('order_wt'),
                        'accepted_pcs': row.get('accepted_pcs'),
                        'accepted_wt': row.get('accepted_wt'),
                        'rejected_pcs': row.get('rejected_pcs'),
                        'rejected_wt': row.get('rejected_wt'),
                        'cancelled_pcs': row.get('cancelled_pcs'),
                        'cancelled_wt': row.get('cancelled_wt'),
                        'barcoded_pcs': row.get('barcoded_pcs'),
                        'barcoded_wt': row.get('barcoded_wt'),
                        'not_barcoded_pcs': row.get('not_barcoded_pcs'),
                        'not_barcoded_wt': row.get('not_barcoded_wt'),
                        'hm_processed_pcs': row.get('hm_processed_pcs'),
                        'hm_testcut_pcs': row.get('hm_testcut_pcs'),
                        'hm_testcut_wt': row.get('hm_testcut_wt'),
                        'hm_passed_pcs': row.get('hm_passed_pcs'),
                        'hm_passed_wt': row.get('hm_passed_wt'),
                        'hm_failed_pcs': row.get('hm_failed_pcs'),
                        'hm_failed_wt': row.get('hm_failed_wt'),
                        'qc_processed_pcs': row.get('qc_processed_pcs'),
                        'qc_pending_pcs': row.get('qc_pending_pcs'),
                        'qc_pending_wt': row.get('qc_pending_wt'),
                        'qc_rejected_pcs': row.get('qc_reject_pcs'),
                        'qc_rejected_wt': row.get('qc_reject_wt'),
                        'qc_passed_pcs': row.get('qc_passed_pcs'),
                        'qc_passed_wt': row.get('qc_passed_wt'),
                        'invoiced_pcs': row.get('invoice_pcs'),
                        'invoiced_wt': row.get('invoiced_wt'),
                        'delivered_pcs': row.get('delivered_pcs'),
                        'delivered_wt': row.get('delivered_wt'),
                        'pending_to_be_delv_pcs': row.get('pending_to_deliver_pcs'),
                        'pending_to_be_delv_wt': row.get('pending_to_deliver_wt'),
                        'pending_to_accepted_pcs': row.get('pending_to_accepted_pcs'),
                        'pending_to_accepted_wt': row.get('pending_to_accepted_wt')
                    })
                db.session.bulk_insert_mappings(OwnerWiseOrderSummarySnapshot, new_records)
                loaded += len(rows)
                now = time.monotonic()
                if now >= next_progress_log:
                    logger.info('Owner Wise Order Summary: loaded %s rows, awaiting commit.', loaded)
                    next_progress_log = now + 30
                rows = cur.fetchmany(batch_size)

        db.session.commit()
        logger.info('Synced %s Owner Wise Order Summary rows in %.2f seconds.', loaded, time.monotonic() - start_time)
        emit('success', f'Sync completed! {loaded} records updated.', 100)
        return {"status": "success", "count": loaded}

    except Exception as e:
        db.session.rollback()
        error_msg = str(e)
        logger.error(f"OwnerWise Sync error: {error_msg}")
        emit('processing' if is_subtask else 'error', f'Sync failed: {error_msg}', 0)
        return {"status": "error", "message": error_msg}
    finally:
        if conn: conn.close()

def sync_pending_order_details_task(
    task_type_override=None, progress_range=(0, 100), is_subtask=False, *, batch_size=2_000,
) -> Dict[str, Any]:
    conn = None
    TASK_TYPE = task_type_override or 'pending_order_details'
    
    def emit(status, message, progress):
        emit_combined_sync_update(status, message, progress, TASK_TYPE, progress_range, is_subtask)

    try:
        emit('processing', 'Starting Pending Order Details Sync...', 5)
        conn = get_external_db_connection()
        conn.set_session(readonly=True, autocommit=False)
        with conn.cursor() as settings_cursor:
            settings_cursor.execute("SET LOCAL statement_timeout = 0")

        emit('processing', 'Fetching data from Azure PostgreSQL...', 20)
        start_time = time.monotonic()
        loaded = 0

        # Serialize snapshot replacements while allowing reports to read the committed snapshot.
        db.session.execute(text('LOCK TABLE pending_order_details_snapshot IN SHARE ROW EXCLUSIVE MODE'))
        with conn.cursor(name='pending_order_details_sync', cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT * FROM ext_view.vw_pending_order_details")
            rows = cur.fetchmany(batch_size)
            emit('processing', 'Updating the local Pending Order Details snapshot in batches...', 50)
            db.session.query(PendingOrderDetailsSnapshot).delete(synchronize_session=False)

            while rows:
                new_records = [{
                    'location': row.get('location'),
                    'branch_id': row.get('branch_id'),
                    'state_id': str(row['state_id']).strip() if row.get('state_id') is not None else None,
                    'state_name': str(row['state_name']).strip() if row.get('state_name') is not None else None,
                    'supplier': row.get('supplier'),
                    'order_date': row.get('order_date'),
                    'order_type': row.get('order_type'),
                    'order_request_type': row.get('order_request_type'),
                    'order_ro': row.get('order_ro'),
                    'division': row.get('division'),
                    'group_name': row.get('group'),
                    'purity': row.get('purity'),
                    'classification': row.get('classification'),
                    'make': row.get('make'),
                    'collection': row.get('collection'),
                    'classification_owner': row.get('classification_owner'),
                    'collection_owner': row.get('collection_owner'),
                    'make_owner': row.get('make_owner'),
                    'provision_type': row.get('provision_type'),
                    'branch_type': row.get('branch_type'),
                    'branch_provision_type': row.get('branch_provision_type'),
                    'qc_ro': row.get('qc_ro'),
                    'customer_order_type': row.get('customer_order_type'),
                    'is_discount_party': row.get('is_discount_party'),
                    'business_head_name': row.get('business_head_name'),
                    'bh_emp_code': row.get('bh_emp_code'),
                    'accept_pending_pcs': row.get('accept_pending_pcs') or 0,
                    'accept_pending_wt': row.get('accept_pending_wt') or 0.0,
                    'process_pending_pcs': row.get('process_pending_pcs') or 0,
                    'process_pending_wt': row.get('process_pending_wt') or 0.0,
                    'barcode_pending_pcs': row.get('barcode_pending_pcs') or 0,
                    'barcode_pending_wt': row.get('barcode_pending_wt') or 0.0,
                    'hallmark_pending_pcs': row.get('hallmark_pending_pcs') or 0,
                    'hallmark_pending_wt': row.get('hallmark_pending_wt') or 0.0,
                    'qc_issue_pending_pcs': row.get('qc_issue_pending_pcs') or 0,
                    'qc_issue_pending_wt': row.get('qc_issue_pending_wt') or 0.0,
                    'qc_complete_pending_pcs': row.get('qc_complete_pending_pcs') or 0,
                    'qc_complete_pending_wt': row.get('qc_complete_pending_wt') or 0.0,
                    'invoice_pending_pcs': row.get('invoice_pending_pcs') or 0,
                    'invoice_pending_wt': row.get('invoice_pending_wt') or 0.0,
                    'total_pcs': row.get('total_pcs') or 0,
                    'total_weight': row.get('total_wt') or 0.0
                } for row in rows]
                db.session.bulk_insert_mappings(PendingOrderDetailsSnapshot, new_records)
                loaded += len(rows)
                rows = cur.fetchmany(batch_size)

        db.session.commit()
        logger.info('Synced %s pending order details in %.2f seconds.', loaded, time.monotonic() - start_time)
        emit('success', f'Sync completed! {loaded} records updated.', 100)
        return {"status": "success", "count": loaded}

    except Exception as e:
        db.session.rollback()
        error_msg = str(e)
        logger.error(f"Pending Order Details sync failed: {error_msg}")
        emit('processing' if is_subtask else 'error', f'Sync failed: {error_msg}', 0)
        return {"status": "error", "message": error_msg}
    finally:
        if conn: conn.close()


def sync_active_order_details_task(
    task_type_override=None, progress_range=(0, 100), is_subtask=False, *, batch_size=2_000,
) -> Dict[str, Any]:
    from app.models.snapshots import ActiveOrderDetailsSnapshot
    conn = None
    TASK_TYPE = task_type_override or 'active_order_details'
    
    def emit(status, message, progress):
        emit_combined_sync_update(status, message, progress, TASK_TYPE, progress_range, is_subtask)

    try:
        emit('processing', 'Starting Active Orders Sync...', 5)
        conn = get_external_db_connection()
        conn.set_session(readonly=True, autocommit=False)
        with conn.cursor() as settings_cursor:
            settings_cursor.execute("SET LOCAL statement_timeout = '3min'")
        
        emit('processing', 'Fetching data from Azure PostgreSQL...', 20)
        query = "SELECT * FROM ext_view.vw_active_order_details"
        
        start_time = time.monotonic()
        loaded = 0
        with conn.cursor(name='active_order_details_sync', cursor_factory=RealDictCursor) as cur:
            cur.execute(query)
            rows = cur.fetchmany(batch_size)

            db.session.execute(text("SET LOCAL lock_timeout = '15s'"))
            db.session.execute(text("SET LOCAL statement_timeout = '3min'"))
            db.session.execute(text(
                f'LOCK TABLE {ActiveOrderDetailsSnapshot.__tablename__} IN SHARE ROW EXCLUSIVE MODE'
            ))
            db.session.query(ActiveOrderDetailsSnapshot).delete(synchronize_session=False)
            logger.info('Active Order Details: loading local snapshot in batches.')
            emit('processing', 'Updating the local snapshot in batches...', 50)
            next_progress_log = time.monotonic() + 30

            while rows:
                new_records = []
                for row in rows:
                    new_records.append({
                        'supplier': row.get('supplier'),
                        'order_type': row.get('order_type'),
                        'order_request_type': row.get('order_request_type'),
                        'order_ro': row.get('order_ro'),
                        'division': row.get('division'),
                        'group_name': row.get('group'),
                        'purity': row.get('purity'),
                        'classification': row.get('classification'),
                        'make': row.get('make'),
                        'collection': row.get('collection'),
                        'classification_owner': row.get('classification_owner'),
                        'collection_owner': row.get('collection_owner'),
                        'make_owner': row.get('make_owner'),
                        'provision_type': row.get('provision_type'),
                        'branch_type': row.get('branch_type'),
                        'branch_provision_type': row.get('branch_provision_type'),
                        'accepted_pcs': row.get('accepted_pcs') or 0,
                        'accepted_wt': row.get('accepted_wt') or 0.0,
                        'process_completed_pcs': row.get('process_completed_pcs') or 0,
                        'process_completed_wt': row.get('process_completed_wt') or 0.0,
                        'barcoded_pcs': row.get('barcoded_pcs') or 0,
                        'barcoded_wt': row.get('barcoded_wt') or 0.0,
                        'hallmarked_pcs': row.get('hallmarked_pcs') or 0,
                        'hallmarked_wt': row.get('hallmarked_wt') or 0.0,
                        'qc_issued_pcs': row.get('qc_issued_pcs') or 0,
                        'qc_issued_wt': row.get('qc_issued_wt') or 0.0,
                        'qc_completed_pcs': row.get('qc_completed_pcs') or 0,
                        'qc_completed_wt': row.get('qc_completed_wt') or 0.0,
                        'invoiced_pcs': row.get('invoiced_pcs') or 0,
                        'invoiced_wt': row.get('invoiced_wt') or 0.0,
                        'total_pcs': row.get('total_pcs') or 0,
                        'total_weight': row.get('total_weight') or 0.0
                    })
                db.session.bulk_insert_mappings(ActiveOrderDetailsSnapshot, new_records)
                loaded += len(rows)
                now = time.monotonic()
                if now >= next_progress_log:
                    logger.info('Active Order Details: loaded %s rows, awaiting commit.', loaded)
                    next_progress_log = now + 30
                rows = cur.fetchmany(batch_size)

        db.session.commit()
        logger.info('Synced %s Active Order Details rows in %.2f seconds.', loaded, time.monotonic() - start_time)
        emit('success', f'Sync completed! {loaded} records updated.', 100)
        return {"status": "success", "count": loaded}

    except Exception as e:
        db.session.rollback()
        error_msg = str(e)
        logger.error(f"Active Orders sync failed: {error_msg}")
        emit('processing' if is_subtask else 'error', f'Sync failed: {error_msg}', 0)
        return {"status": "error", "message": error_msg}
    finally:
        if conn: conn.close()


def sync_process_level_delay_data_task() -> Dict[str, Any]:
    conn = None
    try:
        emit_sync_update('processing', 'Starting Process Level Delay Sync...', 5, 'process_delay')
        conn = get_external_db_connection()
        cur = conn.cursor(cursor_factory=RealDictCursor)
        
        emit_sync_update('processing', 'Fetching analytical data from Azure...', 20, 'process_delay')
        query = """SELECT ext_view_v2.set_view_mode('Pending');
                    WITH
            qc_agg AS (
                SELECT
                order_id,
                MAX(qc_completed_at)::date AS qc_date,
                MAX(qc_completed_at) FILTER (WHERE qc_status_name <> 'Passed')::date AS qc_rejected_date,
                CASE
                    WHEN BOOL_OR(qc_status_name = 'Reject') THEN 'Rejected'
                    WHEN BOOL_OR(qc_status_name = 'Passed')
                    OR BOOL_OR(qc_status_name = 'Accepted with issue') THEN 'Passed'
                ELSE 'Not Passed'
                END AS qc_status
                FROM ext_view_v2.vw_order_qc_details
                GROUP BY order_id
            ),

            hm_agg AS (
                SELECT
                order_id,
                MAX(hm_issued_delivery_challan_date)::date AS hallmark_date,
                CASE
                    WHEN BOOL_OR(hm_status = 'Passed') THEN 'Passed'
                    ELSE 'Not Passed'
                END AS hallmark_status
                FROM ext_view.vw_order_hallmark_details
                GROUP BY order_id
            ),

            base AS (
                SELECT
                od.order_id,
                od.supplier AS party_name,
                od.order_status,
                od.order_date::date  AS order_date,
                od.accepted_on::date AS accepted_date,
                od.barcoded_at::date AS barcoded_date,
                h.hallmark_date,
                h.hallmark_status,
                q.qc_date,
                q.qc_status,
                q.qc_rejected_date
                FROM ext_view.vw_order_details od
                LEFT JOIN qc_agg q ON q.order_id = od.order_id
                LEFT JOIN hm_agg h ON h.order_id = od.order_id
            ),

            status_rows AS (
                SELECT
                    order_id,
                    party_name,
                    'Order Accepted' AS completed_process_level,
                    accepted_date    AS last_completed_date
                FROM base
                WHERE accepted_date IS NOT NULL

                UNION ALL
                SELECT order_id, party_name, 'Barcoded', barcoded_date
                FROM base
                WHERE barcoded_date IS NOT NULL

                UNION ALL
                SELECT order_id, party_name, 'Hallmark Completed', hallmark_date
                FROM base
                WHERE hallmark_date IS NOT NULL
                    AND hallmark_status = 'Passed'

                UNION ALL
                SELECT order_id, party_name, 'QC Completed', COALESCE(qc_date, CURRENT_DATE) AS  qc_date
                FROM base
                WHERE   qc_status = 'Passed'

                UNION ALL
                SELECT order_id, party_name, 'QC Rejected', qc_rejected_date
                FROM base
                WHERE  qc_status = 'Rejected'

                UNION ALL
                SELECT
                    order_id,
                    party_name,
                    'Invoiced',
                    COALESCE(qc_date, hallmark_date, barcoded_date, accepted_date, order_date)
                FROM base
                WHERE order_status ILIKE '%Invoice Approved%'
                    OR order_status ILIKE '%RO Received%'

                UNION ALL
                SELECT
                    order_id,
                    party_name,
                    'Delivered',
                    COALESCE(qc_date, hallmark_date, barcoded_date, accepted_date, order_date)
                FROM base
                WHERE order_status ILIKE '%RO Received%'
            ),

            stage_flow AS (
                SELECT *
                FROM (VALUES
                ('Order Accepted',     'Barcoded',           'Barcoding', 1),
                ('Barcoded',           'Hallmark Completed', 'Hallmark',  2),
                ('Hallmark Completed', 'QC Completed',       'QC',        3),
                ('QC Completed',       'Invoiced',           'Invoice',   4),
                ('Invoiced',           'Delivered',          'Delivery',  5),
                ('Delivered',          NULL,                'Completed', 6),
                ('QC Rejected',        NULL,                'Rejected',  35)
                ) AS t(curr_stage, next_stage, next_process_level, seq)
            ),

            joined AS (
                SELECT
                c.order_id,
                c.party_name,
                c.completed_process_level AS completed_process,
                c.last_completed_date     AS completed_date,
                f.next_stage,
                f.next_process_level      AS next_process,
                f.seq,
                n.last_completed_date     AS next_completed_date,
                (CURRENT_DATE - c.last_completed_date) AS days_waiting
                FROM status_rows c
                JOIN stage_flow f
                ON f.curr_stage = c.completed_process_level
                LEFT JOIN status_rows n
                ON n.order_id = c.order_id
                AND (
                    (f.next_stage <> 'QC Completed' AND n.completed_process_level = f.next_stage)
                OR (f.next_stage = 'QC Completed' AND n.completed_process_level IN ('QC Completed', 'QC Rejected'))
                )
                WHERE c.last_completed_date IS NOT NULL
            )

            SELECT
            party_name,
            completed_process AS completed_process_level,
            COUNT(DISTINCT order_id) AS completed_quantity,
            next_process AS next_process_level,

            COUNT(DISTINCT order_id) FILTER (
                WHERE next_stage IS NOT NULL
                AND next_completed_date IS NULL
            ) AS "Pending Qty",

            COUNT(DISTINCT order_id) FILTER (
                WHERE next_stage IS NOT NULL
                AND next_completed_date IS NULL
                AND days_waiting BETWEEN 1 AND 2
            ) AS "Window 1-2",

            COUNT(DISTINCT order_id) FILTER (
                WHERE next_stage IS NOT NULL
                AND next_completed_date IS NULL
                AND days_waiting BETWEEN 3 AND 4
            ) AS "Window 3-4",

            COUNT(DISTINCT order_id) FILTER (
                WHERE next_stage IS NOT NULL
                AND next_completed_date IS NULL
                AND days_waiting BETWEEN 5 AND 10
            ) AS "Window 5-10",

            COUNT(DISTINCT order_id) FILTER (
                WHERE next_stage IS NOT NULL
                AND next_completed_date IS NULL
                AND days_waiting > 10
            ) AS "Window 10+",
            seq AS sort_order

            FROM joined
            GROUP BY
            party_name,
            completed_process,
            next_process,
            seq
            ORDER BY
            party_name,
            seq;
        """
        
        start_time = time.time()
        cur.execute("SET statement_timeout = 0")
        cur.execute(query)
        rows = cur.fetchall()
        duration = time.time() - start_time
        
        logger.info(f"ProcessDelay query took {duration:.2f} seconds.")
        emit_sync_update('processing', f'Fetched {len(rows)} analytical rows in {int(duration)}s. Updating local snapshot...', 60, 'process_delay')
        
        db.session.query(PartyProcessAgeingSnapshot).delete()
        new_records = []
        for row in rows:
            record = PartyProcessAgeingSnapshot(
                party_name=row.get('party_name'),
                completed_process_level=row.get('completed_process_level'),
                completed_quantity=row.get('completed_quantity'),
                next_process_level=row.get('next_process_level'),
                time_window_1_2_days=row.get('Window 1-2'),
                time_window_2_4_days=row.get('Window 3-4'),
                time_window_5_10_days=row.get('Window 5-10'),
                time_window_more_than_10_days=row.get('Window 10+'),
                sort_order=row.get('sort_order') or 0,
                report_date=db.func.current_date()
            )
            new_records.append(record)
        
        db.session.add_all(new_records)
        db.session.commit()
        
        emit_sync_update('success', f'Process Delay Sync completed! {len(rows)} records updated.', 100, 'process_delay')
        return {"status": "success", "count": len(rows)}
    except Exception as e:
        db.session.rollback()
        error_msg = str(e)
        logger.error(f"ProcessDelay Sync error: {error_msg}")
        emit_sync_update('error', f'Sync failed: {error_msg}', 0, 'process_delay')
        return {"status": "error", "message": error_msg}
    finally:
        if conn: conn.close()

def sync_outstanding_purchase_order_data_task() -> Dict[str, Any]:
    conn = None
    try:
        emit_sync_update('processing', 'Starting Outstanding PO Sync...', 5, 'outstanding_po')
        conn = get_external_db_connection()
        conn.set_session(readonly=True, autocommit=False)
        with conn.cursor() as settings_cursor:
            settings_cursor.execute("SET LOCAL statement_timeout = 0")
        
        emit_sync_update('processing', 'Fetching PO data from Azure...', 20, 'outstanding_po')
        query = """
          SELECT
                od.supplier AS party,
                od.order_no AS order_number,
                od.order_date AS order_date,
                opd.classification,
                opd.classification_owner,
                opd.make,
                opd.make_owner,
                opd.collection,
                opd.collection_owner,
                opd.section,
                opd.division,
                opd."group",
                opd.purity,
                od.order_ro AS purchase_ro,
                CASE WHEN inv.order_receipt_created_at IS NOT NULL THEN 'Y' ELSE 'N' END AS receipt_present,
                COUNT(*) AS order_pieces,
                SUM(od.required_weight) AS order_weight,
                COUNT(*) FILTER (WHERE od.accepted_on IS NOT NULL AND od.rejected_on IS NULL) AS accepted_pieces,
                SUM(od.required_weight) FILTER (WHERE od.accepted_on IS NOT NULL AND od.rejected_on IS NULL) AS accepted_weight
                FROM ext_view.vw_order_details od
                JOIN ext_view.vw_order_product_details opd
                ON opd.order_id = od.order_id
                LEFT JOIN ext_view.vw_order_supplier_invoice_summary inv
                ON inv.order_id = od.order_id
                GROUP BY
                od.supplier,
                od.order_no,
                od.order_date,
                opd.classification,
                opd.classification_owner,
                opd.make,
                opd.make_owner,
                opd.collection,
                opd.collection_owner,
                opd.section,
                opd.division,
                opd."group",
                opd.purity,
                od.order_ro,
                (inv.order_receipt_created_at IS NOT NULL);
    """
        
        start_time = time.monotonic()
        batch_size = 30_000
        loaded = 0
        logger.info('Outstanding PO: opening source cursor with %s-row batches.', batch_size)
        with conn.cursor(name='outstanding_po_sync', cursor_factory=RealDictCursor) as cur:
            cur.execute(query)
            rows = cur.fetchmany(batch_size)
            logger.info('Outstanding PO: fetched first %s rows in %.2f seconds.',
                        len(rows), time.monotonic() - start_time)

            db.session.execute(text("SET LOCAL lock_timeout = '15s'"))
            db.session.execute(text(
                f'LOCK TABLE {OutstandingPurchaseOrderStatusSnapshot.__tablename__} '
                'IN SHARE ROW EXCLUSIVE MODE'
            ))
            db.session.query(OutstandingPurchaseOrderStatusSnapshot).delete(synchronize_session=False)
            while rows:
                records = [dict(row) for row in rows]
                db.session.bulk_insert_mappings(OutstandingPurchaseOrderStatusSnapshot, records)
                loaded += len(rows)
                logger.info('Outstanding PO: loaded %s rows, awaiting commit.', loaded)
                emit_sync_update('processing', f'Loaded {loaded:,} PO records. Importing in batches...',
                                 60, 'outstanding_po')
                del records, rows
                rows = cur.fetchmany(batch_size)

        logger.info('Outstanding PO: committing %s rows.', loaded)
        db.session.commit()
        logger.info('Synced %s Outstanding PO rows in %.2f seconds.',
                    loaded, time.monotonic() - start_time)
        emit_sync_update('success', f'Outstanding PO Sync completed! {loaded} records updated.',
                         100, 'outstanding_po')
        return {"status": "success", "count": loaded}
    except Exception as e:
        db.session.rollback()
        error_msg = str(e)
        logger.error(f"OutstandingPO Sync error: {error_msg}")
        emit_sync_update('error', f'Sync failed: {error_msg}', 0, 'outstanding_po')
        return {"status": "error", "message": error_msg}
    finally:
        if conn: conn.close()

def sync_stage_level_delay_data_task() -> Dict[str, Any]:
    """Sync StageLevel Delay data using the provided analytical query."""
    conn = None
    try:
        emit_sync_update('processing', 'Starting StageLevel Delay Sync...', 5, 'stage_delay')
        conn = get_external_db_connection()
        conn.set_session(readonly=True, autocommit=False)
        with conn.cursor() as settings_cursor:
            settings_cursor.execute("SET LOCAL statement_timeout = 0")
        
        emit_sync_update('processing', 'Fetching data from Azure...', 20, 'stage_delay')
        query = """
        SELECT ext_view_v2.set_view_mode('Pending');
WITH
qc_agg AS (
  SELECT
    order_id,
    MAX(qc_completed_at)::date AS qc_date,
    MAX(qc_completed_at) FILTER (WHERE qc_status_name <> 'Passed')::date AS qc_rejected_date,
    CASE
      WHEN BOOL_OR(qc_status_name = 'Reject') THEN 'Rejected'
      WHEN BOOL_OR(qc_status_name = 'Passed')
        OR BOOL_OR(qc_status_name = 'Accepted with issue') THEN 'Passed'
      ELSE 'Not Passed'
    END AS qc_status
  FROM ext_view_v2.vw_order_qc_details
  GROUP BY order_id
),

hm_agg AS (
  SELECT
    order_id,
    MAX(hm_issued_delivery_challan_date)::date AS hallmark_date,
    CASE
      WHEN BOOL_OR(hm_status = 'Passed') THEN 'Passed'
      ELSE 'Not Passed'
    END AS hallmark_status
  FROM ext_view.vw_order_hallmark_details
  GROUP BY order_id
),

/* Direct fetch (not MAX). Keeps 1 row per order_id to prevent join duplicates */
prod_one AS (
  SELECT DISTINCT ON (order_id)
    order_id,
    classification_owner,
    make_owner,
    collection_owner,
    division,
    "group",
    purity
  FROM ext_view.vw_order_product_details
  ORDER BY order_id
),

base AS (
  SELECT
    od.order_id,
    od.supplier AS party_name,
    od.order_ro,
    od.order_no,
    od.order_status,
    od.order_date::date  AS order_date,
    od.accepted_on::date AS accepted_date,
    od.barcoded_at::date AS barcoded_date,
    od.barcode,

    p.classification_owner,
    p.make_owner,
    p.collection_owner,
    p.division,
    p."group",
    p.purity,

    h.hallmark_date,
    h.hallmark_status,
    q.qc_date,
    q.qc_status,
    q.qc_rejected_date
  FROM ext_view.vw_order_details od
  LEFT JOIN prod_one p ON p.order_id = od.order_id
  LEFT JOIN qc_agg  q  ON q.order_id = od.order_id
  LEFT JOIN hm_agg  h  ON h.order_id = od.order_id
),

status_rows AS (
  SELECT
    order_id, party_name, order_ro, order_no,
    classification_owner, make_owner, collection_owner, division, "group", purity,
    order_date, barcode,
    'Order Accepted' AS completed_process_level,
    accepted_date    AS last_completed_date
  FROM base
  WHERE accepted_date IS NOT NULL

  UNION ALL
  SELECT
    order_id, party_name, order_ro, order_no,
    classification_owner, make_owner, collection_owner, division, "group", purity,
    order_date, barcode,
    'Barcoded', barcoded_date
  FROM base
  WHERE barcoded_date IS NOT NULL

  UNION ALL
  SELECT
    order_id, party_name, order_ro, order_no,
    classification_owner, make_owner, collection_owner, division, "group", purity,
    order_date, barcode,
    'Hallmark Completed', hallmark_date
  FROM base
  WHERE hallmark_date IS NOT NULL
    AND hallmark_status = 'Passed'

  UNION ALL
  SELECT
    order_id, party_name, order_ro, order_no,
    classification_owner, make_owner, collection_owner, division, "group", purity,
    order_date, barcode,
    'QC Completed', COALESCE(qc_date, CURRENT_DATE)
  FROM base
  WHERE qc_status = 'Passed'

  UNION ALL
  SELECT
    order_id, party_name, order_ro, order_no,
    classification_owner, make_owner, collection_owner, division, "group", purity,
    order_date, barcode,
    'QC Rejected', qc_rejected_date
  FROM base
  WHERE qc_status = 'Rejected'

  UNION ALL
  SELECT
    order_id, party_name, order_ro, order_no,
    classification_owner, make_owner, collection_owner, division, "group", purity,
    order_date, barcode,
    'Invoiced',
    COALESCE(qc_date, hallmark_date, barcoded_date, accepted_date, order_date)
  FROM base
  WHERE order_status ILIKE '%Invoice Approved%'
     OR order_status ILIKE '%RO Received%'

  UNION ALL
  SELECT
    order_id, party_name, order_ro, order_no,
    classification_owner, make_owner, collection_owner, division, "group", purity,
    order_date, barcode,
    'Delivered',
    COALESCE(qc_date, hallmark_date, barcoded_date, accepted_date, order_date)
  FROM base
  WHERE order_status ILIKE '%RO Received%'
),

/* keep only the latest date per (order_id, stage) */
status_rows_dedup AS (
  SELECT DISTINCT ON (order_id, completed_process_level)
    *
  FROM status_rows
  WHERE last_completed_date IS NOT NULL
  ORDER BY order_id, completed_process_level, last_completed_date DESC
),

stage_flow AS (
  SELECT *
  FROM (VALUES
    ('Order Accepted',     'Barcoded',           'Barcoding', 1),
    ('Barcoded',           'Hallmark Completed', 'Hallmark',  2),
    ('Hallmark Completed', 'QC Completed',       'QC',        3),
    ('QC Completed',       'Invoiced',           'Invoice',   4),
    ('Invoiced',           'Delivered',          'Delivery',  5),
    ('Delivered',          NULL,                'Completed', 6),
    ('QC Rejected',        NULL,                'Rejected',  35)
  ) AS t(curr_stage, next_stage, next_process_level, seq)
),

joined AS (
  SELECT
    c.*,
    f.next_stage,
    f.next_process_level AS next_process_level,
    f.seq,
    n.last_completed_date AS next_completed_date,
    (CURRENT_DATE - c.last_completed_date) AS days_waiting
  FROM status_rows_dedup c
  JOIN stage_flow f
    ON f.curr_stage = c.completed_process_level
  LEFT JOIN status_rows_dedup n
    ON n.order_id = c.order_id
   AND (
        (f.next_stage <> 'QC Completed' AND n.completed_process_level = f.next_stage)
     OR (f.next_stage = 'QC Completed' AND n.completed_process_level IN ('QC Completed', 'QC Rejected'))
   )
),

/* optional: only latest stage per item (recommended) */
current_stage AS (
  SELECT DISTINCT ON (order_id)
    *
  FROM joined
  ORDER BY order_id, seq DESC, last_completed_date DESC
)

SELECT
  order_id,
  party_name,
  order_ro,
  order_no,

  classification_owner,
  make_owner,
  collection_owner,
  division,
  "group",
  purity,
  order_date,
  barcode,

  completed_process_level,
  last_completed_date AS completed_date,

  next_process_level,
  days_waiting,
  seq,

  CASE
    WHEN next_stage IS NOT NULL AND next_completed_date IS NULL AND days_waiting BETWEEN 1 AND 2 THEN '1-2'
    WHEN next_stage IS NOT NULL AND next_completed_date IS NULL AND days_waiting BETWEEN 3 AND 4 THEN '3-4'
    WHEN next_stage IS NOT NULL AND next_completed_date IS NULL AND days_waiting BETWEEN 5 AND 10 THEN '5-10'
    WHEN next_stage IS NOT NULL AND next_completed_date IS NULL AND days_waiting > 10 THEN '10+'
    WHEN next_stage IS NOT NULL AND next_completed_date IS NULL THEN '0'
    ELSE NULL
  END AS pending_window

FROM current_stage;
        """
        
        start_time = time.monotonic()
        batch_size = 30_000
        loaded = 0
        logger.info('Stage Delay: opening source cursor with %s-row batches.', batch_size)
        with conn.cursor(name='stage_delay_sync', cursor_factory=RealDictCursor) as cur:
            cur.execute(query)
            rows = cur.fetchmany(batch_size)
            logger.info('Stage Delay: fetched first %s rows in %.2f seconds.',
                        len(rows), time.monotonic() - start_time)

            db.session.execute(text("SET LOCAL lock_timeout = '15s'"))
            db.session.execute(text(
                f'LOCK TABLE "{StageLevelDelaySnapshot.__tablename__}" IN SHARE ROW EXCLUSIVE MODE'
            ))
            snapshot_date = db.session.execute(text('SELECT CURRENT_DATE')).scalar_one()
            db.session.query(StageLevelDelaySnapshot).delete(synchronize_session=False)
            while rows:
                records = []
                for row in rows:
                    records.append(dict(
                        classification_owner=row.get('classification_owner'),
                        make_owner=row.get('make_owner'),
                        collection_owner=row.get('collection_owner'),
                        division=row.get('division'),
                        group=row.get('group'),
                        purity=row.get('purity'),
                        purchase_ro=row.get('order_ro'),
                        order_number=row.get('order_no'),
                        order_date=row.get('order_date'),
                        barcode_number=row.get('barcode'),
                        barcode_last_step_date=row.get('completed_date'),
                        party=row.get('party_name'),
                        completed_process_level=row.get('completed_process_level'),
                        next_process_level=row.get('next_process_level'),
                        seq=row.get('seq'),
                        time_window_1_2_days=int(row.get('pending_window') == '1-2'),
                        time_window_3_4_days=int(row.get('pending_window') == '3-4'),
                        time_window_5_10_days=int(row.get('pending_window') == '5-10'),
                        time_window_more_than_10_days=int(row.get('pending_window') == '10+'),
                        snapshot_date=snapshot_date
                    ))
                db.session.bulk_insert_mappings(StageLevelDelaySnapshot, records)
                loaded += len(rows)
                logger.info('Stage Delay: loaded %s rows, awaiting commit.', loaded)
                emit_sync_update('processing', f'Loaded {loaded:,} Stage Delay records. Importing in batches...',
                                 60, 'stage_delay')
                del records, rows
                rows = cur.fetchmany(batch_size)

        logger.info('Stage Delay: committing %s rows.', loaded)
        db.session.commit()
        logger.info('Synced %s Stage Delay rows in %.2f seconds.',
                    loaded, time.monotonic() - start_time)
        emit_sync_update('success', f'StageLevel Delay Sync completed! {loaded} records updated.',
                         100, 'stage_delay')
        return {"status": "success", "count": loaded}
    except Exception as e:
        db.session.rollback()
        error_msg = str(e)
        logger.error(f"StageLevelDelay Sync error: {error_msg}")
        emit_sync_update('error', f'Sync failed: {error_msg}', 0, 'stage_delay')
        return {"status": "error", "message": error_msg}
    finally:
        if conn: conn.close()


def sync_order_delay_tracking_data_task() -> Dict[str, Any]:
    """Sync Order Delay Tracking data using the provided analytical query."""
    conn = None
    try:
        emit_sync_update('processing', 'Starting Order Delay Tracking Sync...', 5, 'order_delay_tracking')
        conn = get_external_db_connection()
        conn.set_session(readonly=True, autocommit=False)
        with conn.cursor() as settings_cursor:
            settings_cursor.execute("SET LOCAL statement_timeout = 0")
        
        emit_sync_update('processing', 'Fetching data from Azure...', 20, 'order_delay_tracking')
        query = """
            WITH production_orders AS MATERIALIZED (
                SELECT DISTINCT order_id
                FROM ext_view.vw_order_status_process
                WHERE status IN ('Process Pending', 'Barcode Pending')
            ),
            qc_orders AS MATERIALIZED (
                SELECT DISTINCT order_id
                FROM ext_view.vw_order_status_process
                WHERE process = 'Final QC'
            ),
            base_orders AS MATERIALIZED (
                SELECT
                    od.order_id,
                    od.po_id, 
                    od.cancelled_on 
                FROM ext_view.vw_order_details od
            ),

            prod_bucket AS (
                SELECT
                    bo.order_id,
                    CASE
                        WHEN po.delivery_target_date IS NULL THEN NULL
                        WHEN CURRENT_DATE > po.delivery_target_date
                            THEN CURRENT_DATE - po.delivery_target_date
                        ELSE 0
                    END AS production_delay_days,

                    CASE
                        WHEN po.delivery_target_date IS NULL THEN NULL
                        WHEN CURRENT_DATE > po.delivery_target_date
                            AND (CURRENT_DATE - po.delivery_target_date) BETWEEN 1 AND 2
                        THEN 1 ELSE 0
                    END AS production_1_2_delay,

                    CASE
                        WHEN po.delivery_target_date IS NULL THEN NULL
                        WHEN CURRENT_DATE > po.delivery_target_date
                            AND (CURRENT_DATE - po.delivery_target_date) BETWEEN 3 AND 4
                        THEN 1 ELSE 0
                    END AS production_3_4_delay,

                    CASE
                        WHEN po.delivery_target_date IS NULL THEN NULL
                        WHEN CURRENT_DATE > po.delivery_target_date
                            AND (CURRENT_DATE - po.delivery_target_date) BETWEEN 5 AND 10
                        THEN 1 ELSE 0
                    END AS production_5_10_delay,

                    CASE
                        WHEN po.delivery_target_date IS NULL THEN NULL
                        WHEN CURRENT_DATE > po.delivery_target_date
                            AND (CURRENT_DATE - po.delivery_target_date) > 10
                        THEN 1 ELSE 0
                    END AS production_gt_10_delay
                FROM base_orders bo
                INNER JOIN production_orders pr
                    ON pr.order_id = bo.order_id
                INNER JOIN ext_view.vw_purchase_order po
                    ON po.po_id = bo.po_id
                WHERE bo.cancelled_on is null
            ),

            qc_bucket AS (
                SELECT
                    bo.order_id,
                    CASE
                        WHEN po.qc_target_date IS NULL THEN NULL
                        WHEN CURRENT_DATE > po.qc_target_date
                            THEN CURRENT_DATE - po.qc_target_date
                        ELSE 0
                    END AS qc_delay_days,

                    CASE
                        WHEN po.qc_target_date IS NULL THEN NULL
                        WHEN CURRENT_DATE > po.qc_target_date
                            AND (CURRENT_DATE - po.qc_target_date) BETWEEN 1 AND 2
                        THEN 1 ELSE 0
                    END AS qc_1_2_delay,

                    CASE
                        WHEN po.qc_target_date IS NULL THEN NULL
                        WHEN CURRENT_DATE > po.qc_target_date
                            AND (CURRENT_DATE - po.qc_target_date) BETWEEN 3 AND 4
                        THEN 1 ELSE 0
                    END AS qc_3_4_delay,

                    CASE
                        WHEN po.qc_target_date IS NULL THEN NULL
                        WHEN CURRENT_DATE > po.qc_target_date
                            AND (CURRENT_DATE - po.qc_target_date) BETWEEN 5 AND 10
                        THEN 1 ELSE 0
                    END AS qc_5_10_delay,

                    CASE
                        WHEN po.qc_target_date IS NULL THEN NULL
                        WHEN CURRENT_DATE > po.qc_target_date
                            AND (CURRENT_DATE - po.qc_target_date) > 10
                        THEN 1 ELSE 0
                    END AS qc_gt_10_delay
                FROM base_orders bo
                INNER JOIN qc_orders q
                    ON q.order_id = bo.order_id
                INNER JOIN ext_view.vw_purchase_order po
                    ON po.po_id = bo.po_id
            )

            SELECT
                po.po_id,
                bo.order_id,
                p.classification_owner,
                p.make_owner,
                p.collection_owner,
                p.make,
                p.collection,
                po.supplier,
                po.po_number,
                po.po_date,
                po.delivery_target_date,
                po.qc_target_date,

                pb.production_delay_days,
                pb.production_1_2_delay,
                pb.production_3_4_delay,
                pb.production_5_10_delay,
                pb.production_gt_10_delay,

                qb.qc_delay_days,
                qb.qc_1_2_delay,
                qb.qc_3_4_delay,
                qb.qc_5_10_delay,
                qb.qc_gt_10_delay

            FROM base_orders bo
            INNER JOIN ext_view.vw_purchase_order po
                ON po.po_id = bo.po_id
            INNER JOIN ext_view.vw_order_product_details p
                ON p.order_id = bo.order_id
            LEFT JOIN prod_bucket pb
                ON pb.order_id = bo.order_id
            LEFT JOIN qc_bucket qb
                ON qb.order_id = bo.order_id
            WHERE pb.order_id IS NOT NULL
            OR qb.order_id IS NOT NULL;
        """
        
        start_time = time.monotonic()
        batch_size = 30_000
        loaded = 0
        logger.info('Order Delay Tracking: opening source cursor with %s-row batches.', batch_size)
        with conn.cursor(name='order_delay_tracking_sync', cursor_factory=RealDictCursor) as cur:
            cur.execute(query)
            rows = cur.fetchmany(batch_size)
            logger.info('Order Delay Tracking: fetched first %s rows in %.2f seconds.',
                        len(rows), time.monotonic() - start_time)

            db.session.execute(text("SET LOCAL lock_timeout = '15s'"))
            db.session.execute(text(
                f'LOCK TABLE "{OrderDelayTrackingSnapshot.__tablename__}" IN SHARE ROW EXCLUSIVE MODE'
            ))
            snapshot_date = db.session.execute(text('SELECT CURRENT_DATE')).scalar_one()
            db.session.query(OrderDelayTrackingSnapshot).delete(synchronize_session=False)
            while rows:
                records = []
                for row in rows:
                    records.append(dict(
                        classification_owner=row.get('classification_owner'),
                        make_owner=row.get('make_owner'),
                        collection_owner=row.get('collection_owner'),
                        delay_1_2_days=row.get('production_1_2_delay'),
                        delay_3_4_days=row.get('production_3_4_delay'),
                        delay_5_10_days=row.get('production_5_10_delay'),
                        delay_more_than_10_days=row.get('production_gt_10_delay'),
                        delay_days=row.get('production_delay_days'),
                        qc_delay_1_2_days=row.get('qc_1_2_delay'),
                        qc_delay_3_4_days=row.get('qc_3_4_delay'),
                        qc_delay_5_10_days=row.get('qc_5_10_delay'),
                        qc_delay_more_than_10_days=row.get('qc_gt_10_delay'),
                        qc_delay_days=row.get('qc_delay_days'),
                        supplier=row.get('supplier'),
                        po_id=row.get('po_id'),
                        order_id=row.get('order_id'),
                        po_number=row.get('po_number'),
                        po_date=row.get('po_date'),
                        delivery_target_date=row.get('delivery_target_date'),
                        qc_target_date=row.get('qc_target_date'),
                        make=row.get('make'),
                        collection=row.get('collection'),
                        snapshot_date=snapshot_date
                    ))
                db.session.bulk_insert_mappings(OrderDelayTrackingSnapshot, records)
                loaded += len(rows)
                logger.info('Order Delay Tracking: loaded %s rows, awaiting commit.', loaded)
                emit_sync_update('processing', f'Loaded {loaded:,} Order Delay Tracking records. Importing in batches...',
                                 60, 'order_delay_tracking')
                del records, rows
                rows = cur.fetchmany(batch_size)

        logger.info('Order Delay Tracking: committing %s rows.', loaded)
        db.session.commit()
        logger.info('Synced %s Order Delay Tracking rows in %.2f seconds.',
                    loaded, time.monotonic() - start_time)
        emit_sync_update('success', f'Order Delay Tracking Sync completed! {loaded} records updated.',
                         100, 'order_delay_tracking')
        return {"status": "success", "count": loaded}
    except Exception as e:
        db.session.rollback()
        error_msg = str(e)
        logger.error(f"OrderDelayTracking Sync error: {error_msg}")
        emit_sync_update('error', f'Sync failed: {error_msg}', 0, 'order_delay_tracking')
        return {"status": "error", "message": error_msg}
    finally:
        if conn: conn.close()

def sync_pending_acceptance_data_task() -> Dict[str, Any]:
    """Sync Pending Acceptance data using the provided analytical query."""
    conn = None
    try:
        emit_sync_update('processing', 'Starting Pending Acceptance Sync...', 5, 'pending_acceptance')
        conn = get_external_db_connection()
        conn.set_session(readonly=True, autocommit=False)
        with conn.cursor() as settings_cursor:
            settings_cursor.execute("SET LOCAL statement_timeout = 0")
        
        emit_sync_update('processing', 'Fetching data from Azure...', 20, 'pending_acceptance')
        query = """
            SELECT 
                a.collection_owner,
                a.make_owner,
                po.supplier,
                a.collection,
                a.classification,
                po.po_number,
                po.po_date,
                po.total_weight,
                po.total_quantity AS order_piece,
                a.order_wt,
                a.accepted_wt,
                a.pending_to_accepted_wt,
                a.pending_to_deliver_pcs,
                a.pending_to_deliver_wt,
                a.not_barcoded_pcs,
                a.not_barcoded_wt,
                a.order_type,
                a.order_request_type,
                a.order_date,
                po.delivery_target_date,
                a.branch_type AS branch_type
            FROM ext_view.vw_ownership_wise_order_summary_with_order_type_and_po_number_b a
            LEFT JOIN ext_view.vw_purchase_order po
                ON po.po_number = a.po_number
            WHERE (a.pending_to_accepted_wt > 0 OR a.pending_to_deliver_pcs > 0 OR a.not_barcoded_pcs > 0) 
            AND a.order_qty <> a.cancelled_pcs
            ORDER BY 
                a.accepted_wt DESC,
                a.pending_to_accepted_wt DESC;
        """
        
        start_time = time.monotonic()
        batch_size = 30_000
        loaded = 0
        logger.info('Pending Acceptance: opening source cursor with %s-row batches.', batch_size)
        with conn.cursor(name='pending_acceptance_sync', cursor_factory=RealDictCursor) as cur:
            cur.execute(query)
            rows = cur.fetchmany(batch_size)
            logger.info('Pending Acceptance: fetched first %s rows in %.2f seconds.',
                        len(rows), time.monotonic() - start_time)

            db.session.execute(text("SET LOCAL lock_timeout = '15s'"))
            db.session.execute(text(
                f'LOCK TABLE "{PendingAcceptanceSnapshot.__tablename__}" IN SHARE ROW EXCLUSIVE MODE'
            ))
            snapshot_date = db.session.execute(text('SELECT CURRENT_DATE')).scalar_one()
            db.session.query(PendingAcceptanceSnapshot).delete(synchronize_session=False)
            while rows:
                records = [dict(row, snapshot_date=snapshot_date) for row in rows]
                db.session.bulk_insert_mappings(PendingAcceptanceSnapshot, records)
                loaded += len(rows)
                logger.info('Pending Acceptance: loaded %s rows, awaiting commit.', loaded)
                emit_sync_update('processing', f'Loaded {loaded:,} Pending Acceptance records. Importing in batches...',
                                 60, 'pending_acceptance')
                del records, rows
                rows = cur.fetchmany(batch_size)

        logger.info('Pending Acceptance: committing %s rows.', loaded)
        db.session.commit()
        logger.info('Synced %s Pending Acceptance rows in %.2f seconds.',
                    loaded, time.monotonic() - start_time)
        emit_sync_update('success', f'Pending Acceptance Sync completed! {loaded} records updated.',
                         100, 'pending_acceptance')
        return {"status": "success", "count": loaded}
    except Exception as e:
        db.session.rollback()
        error_msg = str(e)
        logger.error(f"PendingAcceptance Sync error: {error_msg}")
        emit_sync_update('error', f'Sync failed: {error_msg}', 0, 'pending_acceptance')
        return {"status": "error", "message": error_msg}
    finally:
        if conn: conn.close()

def sync_rejected_weight_data_task() -> Dict[str, Any]:
    """Sync Rejected Weight data using the provided analytical query."""
    conn = None
    try:
        emit_sync_update('processing', 'Starting Rejected Weight Sync...', 5, 'rejected_weight')
        conn = get_external_db_connection()
        conn.set_session(readonly=True, autocommit=False)
        with conn.cursor() as settings_cursor:
            settings_cursor.execute("SET LOCAL statement_timeout = 0")
        
        emit_sync_update('processing', 'Fetching data from Azure...', 20, 'rejected_weight')
        query = """
        SELECT 
            a.collection_owner,
            a.make_owner,
            po.supplier,
            a.collection,
            po.po_number,
            po.po_date,
            po.total_weight,
            po.total_quantity AS order_piece,
            a.order_wt,
            a.accepted_wt,
            a.rejected_wt,
            a.order_type,
            a.order_request_type,
            a.order_date
        FROM ext_view.vw_ownership_wise_order_summary_with_order_type_and_po_number a
        LEFT JOIN ext_view.vw_purchase_order po
            ON po.po_number = a.po_number
        WHERE a.rejected_wt > 0 and  a.order_qty <> a.cancelled_pcs
        ORDER BY 
            a.rejected_wt DESC;
        """
        
        start_time = time.monotonic()
        batch_size = 30_000
        loaded = 0
        logger.info('Rejected Weight: opening source cursor with %s-row batches.', batch_size)
        with conn.cursor(name='rejected_weight_sync', cursor_factory=RealDictCursor) as cur:
            cur.execute(query)
            rows = cur.fetchmany(batch_size)
            logger.info('Rejected Weight: fetched first %s rows in %.2f seconds.',
                        len(rows), time.monotonic() - start_time)

            db.session.execute(text("SET LOCAL lock_timeout = '15s'"))
            db.session.execute(text(
                f'LOCK TABLE "{RejectedWeightSnapshot.__tablename__}" IN SHARE ROW EXCLUSIVE MODE'
            ))
            snapshot_date = db.session.execute(text('SELECT CURRENT_DATE')).scalar_one()
            db.session.query(RejectedWeightSnapshot).delete(synchronize_session=False)
            while rows:
                records = [dict(row, snapshot_date=snapshot_date) for row in rows]
                db.session.bulk_insert_mappings(RejectedWeightSnapshot, records)
                loaded += len(rows)
                logger.info('Rejected Weight: loaded %s rows, awaiting commit.', loaded)
                emit_sync_update('processing', f'Loaded {loaded:,} Rejected Weight records. Importing in batches...',
                                 60, 'rejected_weight')
                del records, rows
                rows = cur.fetchmany(batch_size)

        logger.info('Rejected Weight: committing %s rows.', loaded)
        db.session.commit()
        logger.info('Synced %s Rejected Weight rows in %.2f seconds.',
                    loaded, time.monotonic() - start_time)
        emit_sync_update('success', f'Rejected Weight Sync completed! {loaded} records updated.',
                         100, 'rejected_weight')
        return {"status": "success", "count": loaded}
    except Exception as e:
        db.session.rollback()
        error_msg = str(e)
        logger.error(f"RejectedWeight Sync error: {error_msg}")
        emit_sync_update('error', f'Sync failed: {error_msg}', 0, 'rejected_weight')
        return {"status": "error", "message": error_msg}
    finally:
        if conn: conn.close()

def sync_hallmarking_delayed_data_task() -> Dict[str, Any]:
    """Sync Hallmarking Delayed data using the provided analytical query."""
    conn = None
    try:
        emit_sync_update('processing', 'Starting Hallmarking Delayed Sync...', 5, 'hallmarking_delayed')
        conn = get_external_db_connection()
        conn.set_session(readonly=True, autocommit=False)
        with conn.cursor() as settings_cursor:
            settings_cursor.execute("SET LOCAL statement_timeout = 0")
        
        emit_sync_update('processing', 'Fetching data from Azure...', 20, 'hallmarking_delayed')
        query = """
           WITH base AS MATERIALIZED (
    SELECT
        hm.hm_ro,
        vopd.make_owner,
        vopd.collection_owner,
        vopd.collection,
        hm.hm_agent,
        vod.supplier AS supplier,
        hm.challan_date,
        hm.requested_delivery_challan AS challan_no,
        1 AS pieces,
        COALESCE(vod.barcoded_weight, vod.required_weight) AS weight,
        hm.agent_received_on AS receipt_date,
        hm.receipt_no,
        hm.hm_status,
        vod.cancelled_on
    FROM ext_view.vw_order_hallmark_details hm
    INNER JOIN ext_view.vw_order_details vod
        ON vod.order_id = hm.order_id
    INNER JOIN ext_view.vw_order_product_details vopd
        ON vopd.order_id = hm.order_id
    WHERE hm.hm_status = 'Pending'
      AND hm.agent_received_on IS NOT NULL
      AND CURRENT_DATE - hm.agent_received_on > 2
)
        SELECT
            hm_ro,
            make_owner,
            collection_owner,
            collection,
            hm_agent,
            supplier,
            challan_date,
            challan_no,
            pieces,
            weight,
            receipt_date,
            receipt_no,
            hm_status
        FROM base
        WHERE cancelled_on IS  NULL;
        """
        
        start_time = time.monotonic()
        batch_size = 30_000
        loaded = 0
        logger.info('Hallmarking Delayed: opening source cursor with %s-row batches.', batch_size)
        with conn.cursor(name='hallmarking_delayed_sync', cursor_factory=RealDictCursor) as cur:
            cur.execute(query)
            rows = cur.fetchmany(batch_size)
            logger.info('Hallmarking Delayed: fetched first %s rows in %.2f seconds.',
                        len(rows), time.monotonic() - start_time)

            db.session.execute(text("SET LOCAL lock_timeout = '15s'"))
            db.session.execute(text(
                f'LOCK TABLE "{HallmarkingDelayedSnapshot.__tablename__}" IN SHARE ROW EXCLUSIVE MODE'
            ))
            snapshot_date = db.session.execute(text('SELECT CURRENT_DATE')).scalar_one()
            db.session.query(HallmarkingDelayedSnapshot).delete(synchronize_session=False)
            while rows:
                records = []
                for row in rows:
                    record = dict(row, snapshot_date=snapshot_date)
                    record['office'] = record.pop('hm_ro', None)
                    records.append(record)
                db.session.bulk_insert_mappings(HallmarkingDelayedSnapshot, records)
                loaded += len(rows)
                logger.info('Hallmarking Delayed: loaded %s rows, awaiting commit.', loaded)
                emit_sync_update('processing', f'Loaded {loaded:,} Hallmarking Delayed records. Importing in batches...',
                                 60, 'hallmarking_delayed')
                del record, records, rows
                rows = cur.fetchmany(batch_size)

        logger.info('Hallmarking Delayed: committing %s rows.', loaded)
        db.session.commit()
        logger.info('Synced %s Hallmarking Delayed rows in %.2f seconds.',
                    loaded, time.monotonic() - start_time)
        emit_sync_update('success', f'Hallmarking Delayed Sync completed! {loaded} records updated.',
                         100, 'hallmarking_delayed')
        return {"status": "success", "count": loaded}
    except Exception as e:
        db.session.rollback()
        error_msg = str(e)
        logger.error(f"HallmarkingDelayed Sync error: {error_msg}")
        emit_sync_update('error', f'Sync failed: {error_msg}', 0, 'hallmarking_delayed')
        return {"status": "error", "message": error_msg}
    finally:
        if conn: conn.close()

def sync_showroom_wise_order_summary_task(
    task_type_override=None, progress_range=(0, 100), is_subtask=False, *, batch_size=2_000,
) -> Dict[str, Any]:
    conn = None
    TASK_TYPE = task_type_override or 'showroom_wise_order'
    source_timeout_minutes = 8
    
    def emit(status, message, progress):
        emit_combined_sync_update(status, message, progress, TASK_TYPE, progress_range, is_subtask)

    try:
        emit('processing', 'Starting Showroom Wise Order Summary Sync...', 5)
        conn = get_external_db_connection()
        conn.set_session(readonly=True, autocommit=False)
        with conn.cursor() as settings_cursor:
            settings_cursor.execute('SET LOCAL statement_timeout = %s', (f'{source_timeout_minutes}min',))
        
        emit('processing', 'Fetching Showroom Wise Order Summary from Azure...', 15)
        query = """
SELECT
    business_head_name as business_head,
    ownershippo.supplier AS party,
    ownershippo.order_branch AS location,
    ownershippo.order_ro AS purchase_ro,
    ownershippo.order_type,
    ownershippo.order_request_type,
    ownershippo.batch AS provision_type,
    ownershippo.batch AS branch_provision_type,
    ownershippo.branch_type AS branch_type,
    ownershippo.bh_emp_code,

    ownershippo.classification_owner,
    ownershippo.make_owner,
    ownershippo.make_owner_emp_code,
    ownershippo.collection_owner,
    ownershippo.collection_owner_emp_code,

    ownershippo.supplier,
    ownershippo.po_number,
    ownershippo.po_id,
    ownershippo.order_date,
    ownershippo.order_ro,
    ownershippo.batch,
    ownershippo.division,
    ownershippo."group",
    ownershippo.purity,
    ownershippo.classification,
    ownershippo.make,
    ownershippo.collection,

    ownershippo.order_qty,
    ownershippo.order_wt,

    ownershippo.cancelled_pcs,
    ownershippo.cancelled_wt,

    ownershippo.accepted_pcs,
    ownershippo.accepted_wt,

    ownershippo.pending_to_accepted_pcs,
    ownershippo.pending_to_accepted_wt,

    ownershippo.rejected_pcs,
    ownershippo.rejected_wt,

    ownershippo.barcoded_pcs,
    ownershippo.barcoded_wt,

    ownershippo.not_barcoded_pcs,
    ownershippo.not_barcoded_wt,

    ownershippo.hm_processed_pcs,
    ownershippo.hm_passed_pcs,
    ownershippo.hm_passed_wt,
    ownershippo.hm_failed_pcs,
    ownershippo.hm_failed_wt,
    ownershippo.hm_testcut_pcs,
    ownershippo.hm_testcut_wt,

    ownershippo.qc_processed_pcs,
    ownershippo.qc_pending_pcs,
    ownershippo.qc_pending_wt,
    ownershippo.qc_reject_pcs,
    ownershippo.qc_reject_wt,
    ownershippo.qc_passed_pcs,
    ownershippo.qc_passed_wt,

    ownershippo.invoice_pcs,
    ownershippo.invoiced_wt,

    ownershippo.delivered_pcs,
    ownershippo.delivered_wt,

    ownershippo.pending_to_deliver_pcs,
    ownershippo.pending_to_deliver_wt

FROM ext_view.vw_ownership_wise_order_summary_with_order_type_and_po_number_b AS ownershippo;
        """
        
        start_time = time.monotonic()
        loaded = 0
        today = date.today()
        with conn.cursor(name='showroom_order_summary_sync', cursor_factory=RealDictCursor) as cur:
            logger.info('Showroom Wise Order Summary: opening source cursor with a %s-minute statement timeout.',
                        source_timeout_minutes)
            cur.execute(query)
            rows = cur.fetchmany(batch_size)
            logger.info('Showroom Wise Order Summary: fetched first batch of %s rows in %.2f seconds.',
                        len(rows), time.monotonic() - start_time)

            db.session.execute(text("SET LOCAL lock_timeout = '15s'"))
            db.session.execute(text("SET LOCAL statement_timeout = '3min'"))
            logger.info('Showroom Wise Order Summary: replacing local snapshot.')
            emit('processing', 'Replacing the Showroom Wise Order Summary snapshot...', 50)
            # Serialize writers and let reports keep reading the previous committed snapshot.
            db.session.execute(text(
                'LOCK TABLE showroom_wise_order_summary_snapshot IN SHARE ROW EXCLUSIVE MODE'
            ))
            db.session.query(ShowroomWiseOrderSummarySnapshot).delete(synchronize_session=False)
            next_progress_log = time.monotonic() + 30

            while rows:
                new_records = []
                for row in rows:
                    bh = row.get('business_head')
                    if bh == 'NULL':
                        bh = None
                    new_records.append({
                        'business_head': bh,
                        'party': row.get('party'),
                        'location': row.get('location'),
                        'purchase_ro': row.get('purchase_ro'),
                        'order_type': row.get('order_type'),
                        'order_request_type': row.get('order_request_type'),
                        'provision_type': row.get('provision_type'),
                        'branch_provision_type': row.get('branch_provision_type'),
                        'classification_owner': row.get('classification_owner'),
                        'make_owner': row.get('make_owner'),
                        'make_owner_emp_code': row.get('make_owner_emp_code'),
                        'collection_owner': row.get('collection_owner'),
                        'collection_owner_emp_code': row.get('collection_owner_emp_code'),
                        'supplier': row.get('supplier'),
                        'po_number': row.get('po_number'),
                        'po_id': row.get('po_id'),
                        'order_date': row.get('order_date'),
                        'order_ro': row.get('order_ro'),
                        'batch': row.get('batch'),
                        'branch_type': row.get('branch_type'),
                        'bh_emp_code': row.get('bh_emp_code'),
                        'division': row.get('division'),
                        'group_name': row.get('group'),
                        'purity': row.get('purity'),
                        'classification': row.get('classification'),
                        'make': row.get('make'),
                        'collection': row.get('collection'),
                        'order_qty': row.get('order_qty'),
                        'order_wt': row.get('order_wt'),
                        'cancelled_pcs': row.get('cancelled_pcs'),
                        'cancelled_wt': row.get('cancelled_wt'),
                        'accepted_pcs': row.get('accepted_pcs'),
                        'accepted_wt': row.get('accepted_wt'),
                        'pending_to_accepted_pcs': row.get('pending_to_accepted_pcs'),
                        'pending_to_accepted_wt': row.get('pending_to_accepted_wt'),
                        'rejected_pcs': row.get('rejected_pcs'),
                        'rejected_wt': row.get('rejected_wt'),
                        'barcoded_pcs': row.get('barcoded_pcs'),
                        'barcoded_wt': row.get('barcoded_wt'),
                        'not_barcoded_pcs': row.get('not_barcoded_pcs'),
                        'not_barcoded_wt': row.get('not_barcoded_wt'),
                        'hm_processed_pcs': row.get('hm_processed_pcs'),
                        'hm_passed_pcs': row.get('hm_passed_pcs'),
                        'hm_passed_wt': row.get('hm_passed_wt'),
                        'hm_failed_pcs': row.get('hm_failed_pcs'),
                        'hm_failed_wt': row.get('hm_failed_wt'),
                        'hm_testcut_pcs': row.get('hm_testcut_pcs'),
                        'hm_testcut_wt': row.get('hm_testcut_wt'),
                        'qc_processed_pcs': row.get('qc_processed_pcs'),
                        'qc_pending_pcs': row.get('qc_pending_pcs'),
                        'qc_pending_wt': row.get('qc_pending_wt'),
                        'qc_reject_pcs': row.get('qc_reject_pcs'),
                        'qc_reject_wt': row.get('qc_reject_wt'),
                        'qc_passed_pcs': row.get('qc_passed_pcs'),
                        'qc_passed_wt': row.get('qc_passed_wt'),
                        'invoice_pcs': row.get('invoice_pcs'),
                        'invoiced_wt': row.get('invoiced_wt'),
                        'delivered_pcs': row.get('delivered_pcs'),
                        'delivered_wt': row.get('delivered_wt'),
                        'pending_to_deliver_pcs': row.get('pending_to_deliver_pcs'),
                        'pending_to_deliver_wt': row.get('pending_to_deliver_wt'),
                        'snapshot_date': today
                    })

                db.session.bulk_insert_mappings(ShowroomWiseOrderSummarySnapshot, new_records)
                loaded += len(rows)
                now = time.monotonic()
                if now >= next_progress_log:
                    logger.info('Showroom Wise Order Summary: loaded %s rows, awaiting commit.', loaded)
                    emit('processing', f'Loaded {loaded:,} Showroom records...', 70)
                    next_progress_log = now + 30
                rows = cur.fetchmany(batch_size)

        logger.info('Showroom Wise Order Summary: committing %s rows.', loaded)
        db.session.commit()
        logger.info('Synced %s Showroom Wise Order Summary rows in %.2f seconds.',
                    loaded, time.monotonic() - start_time)
        emit('success', f'Showroom Wise Order Summary Sync completed! {loaded} records updated.', 100)
        return {"status": "success", "count": loaded}
    except Exception as e:
        db.session.rollback()
        error_msg = str(e)
        logger.error(f"ShowroomWiseOrderSummary Sync error: {error_msg}")
        emit('processing' if is_subtask else 'error', f'Sync failed: {error_msg}', 0)
        return {"status": "error", "message": error_msg}
    finally:
        if conn: conn.close()

def sync_owner_and_showroom_wise_task() -> Dict[str, Any]:
    """Combined sync: runs Owner Wise, Showroom Wise, Pending Order Details, and Active Orders."""
    TASK_TYPE = 'owner_showroom_combined'
    result_owner: Dict[str, Any] = {}
    result_showroom: Dict[str, Any] = {}
    result_pending: Dict[str, Any] = {}
    result_active: Dict[str, Any] = {}

    def run_segment(label, task, progress_range):
        for attempt in range(1, 4):
            try:
                result = task(task_type_override=TASK_TYPE,
                              progress_range=progress_range, is_subtask=True, batch_size=30_000)
                if isinstance(result, dict) and result.get('status') == 'success':
                    return result
                error = result.get('message', 'Unsuccessful segment result') if isinstance(result, dict) else 'No segment result'
            except Exception as exc:
                db.session.rollback()
                error = str(exc)
            logger.warning('Combined sync segment %s attempt %s/3 failed: %s', label, attempt, error)
            if attempt == 3:
                raise RuntimeError(f'{label} failed after 3 attempts: {error}')
            emit_sync_update(
                'processing', f'{label} failed. Retrying this segment in 5 seconds '
                f'(attempt {attempt + 1}/3); completed segments will not restart.',
                progress_range[0], TASK_TYPE,
            )
            time.sleep(5)
    
    try:
        emit_sync_update('processing', 'Starting combined Owner, Showroom, Pending Order Details & Active Orders Sync...', 2, TASK_TYPE)

        # ── Step 1: Pending Order Details ─────────────────────────────────
        emit_sync_update('processing', '[1/4] Syncing Pending Order Details...', 5, TASK_TYPE)
        result_pending = run_segment('Pending Order Details', sync_pending_order_details_task, (5, 25))

        # ── Step 2: Active Orders ─────────────────────────────────────────
        emit_sync_update('processing', '[2/4] Syncing Active Orders...', 25, TASK_TYPE)
        result_active = run_segment('Active Orders', sync_active_order_details_task, (25, 45))

        # ── Step 3: Owner Wise ────────────────────────────────────────────
        emit_sync_update('processing', '[3/4] Syncing Owner Wise Order Summary...', 45, TASK_TYPE)
        result_owner = run_segment('Owner Wise Order Summary', sync_owner_wise_data_task, (45, 70))

        # ── Step 4: Showroom Wise ─────────────────────────────────────────
        emit_sync_update('processing', '[4/4] Syncing Showroom Wise Order Summary...', 70, TASK_TYPE)
        result_showroom = run_segment('Showroom Wise Order Summary', sync_showroom_wise_order_summary_task, (70, 95))

        # ── Step 5: Clear Cache ───────────────────────────────────────────
        emit_sync_update('processing', 'Clearing application cache...', 95, TASK_TYPE)
        try:
            clear_report_cache(redis_client)
            cache_msg = "Application cache cleared."
        except Exception as ce:
            logger.error(f"Failed to clear cache during combined sync: {ce}")
            cache_msg = "Cache clear failed (sync succeeded)."

        owner_count = result_owner.get('count', 0)
        showroom_count = result_showroom.get('count', 0)
        pending_count = result_pending.get('count', 0)
        active_count = result_active.get('count', 0)
        emit_sync_update(
            'success',
            f'Combined sync completed! {cache_msg} (Owner: {owner_count}, Showroom: {showroom_count}, Pending: {pending_count}, Active: {active_count})',
            100, TASK_TYPE
        )
        return {"status": "success", "owner_count": owner_count, "showroom_count": showroom_count, "pending_count": pending_count, "active_count": active_count}
    except Exception as e:
        error_msg = str(e)
        logger.error(f"Combined OwnerWise+ShowroomWise Sync error: {error_msg}")
        emit_sync_update('error', f'Combined sync failed: {error_msg}', 0, TASK_TYPE)
        return {"status": "error", "message": error_msg}

def _provision_sync_producer(conn_params, data_queue, stop_event, batch_size, total_to_sync, shared_state):
    """Producer thread: Fetches data batches from Azure, with auto-resume support (duplication-safe)."""
    conn = None
    max_retries = 25
    retry_count = 0
    producer_offset = 0 # Track records successfully put into the queue
    query_template = """
        SELECT "division","group","location","branch_id","provision_mode","provision_mode_filter",
               "purity","classification","sub_classification","section","type","make","collection",
               "master_collection","sub_section","gender","wide_range","range_weight","size",
               "screw_type","prov_pieces","prov_gr_wt","prov_amount","stock_qty","stock_gr_wt",
               "stock_amount","in_shop_pcs","in_shop_wt","in_shop_amt","not_in_shop","in_transit",
               "order_only","req_only","in_transit_wt","order_only_wt","not_in_shop_wt","refill_from_qty",
               "refill_to_qty","refill_from_wt","refill_to_wt","prov_type_filter","short_pcs",
               "short_gr_wt","short_amt","short_percent","excess_pcs","excess_gr_weight","excess_amt",
               "not_in_prov_pcs","not_in_prov_gr_weight","not_in_prov_amt","prov_type",
               "branch_type","branch_status","business_head_name","business_head_emp_code",
               "state","division_id","group_id","purity_id","classification_id",
               "sub_classification_id","section_id","type_id","make_id","collection_id",
               "master_collection_id","sub_section_id","wide_range_id","gender_id","size_id",
               "screw_type_id",
               "last_updated_at"
        FROM  ext_view.vw_prov_and_stock_size_level
        ORDER BY location, division, "group", purity, classification, sub_classification, 
                 section, type, make, collection, master_collection, sub_section, gender, 
                 wide_range, range_weight, size, screw_type, provision_mode, prov_type, 
                 last_updated_at
        LIMIT %s OFFSET %s;
    """

    while retry_count < max_retries and not stop_event.is_set():
        try:
            if retry_count > 0:
                logger.info(f"Retrying Provision Sync (Attempt {retry_count})... Resuming from PRODUCER offset {producer_offset}")
                time.sleep(5)  # Wait for connection to stabilize
            
            # 2. Chunked fetching loop: Continues until all records are fetched
            while producer_offset < total_to_sync and not stop_event.is_set():
                # Establish a FRESH connection for EVERY batch to prevent SSL/Duration timeouts
                conn = None
                try:
                    conn = get_external_db_connection()
                    with conn.cursor() as s_cur:
                        s_cur.execute("SET statement_timeout = 0")
                    
                    cur = conn.cursor(cursor_factory=RealDictCursor)
                    
                    # Fetch a specific block of data
                    cur.execute(query_template, (batch_size, producer_offset))
                    rows = cur.fetchall()
                    
                    if not rows:
                        break # End of data
                    
                    # Signal progress and move to next block
                    put_success = False
                    while not put_success and not stop_event.is_set():
                        try:
                            data_queue.put(rows, timeout=1)
                            producer_offset += len(rows) # Correctly update after successful put
                            put_success = True
                        except queue.Full:
                            continue
                finally:
                    if conn:
                        try: conn.close()
                        except: pass

            # If we reached the end, signal completion and exit producer
            # If we reached the end, signal completion and exit producer
            if producer_offset >= total_to_sync:
                # Block until there is space to signal EOF (up to 10 mins)
                data_queue.put(None, timeout=600)
                return # SUCCESSFUL PRODUCER EXIT
            
        except Exception as e:
            retry_count += 1
            error_trace = traceback.format_exc()
            logger.error(f"Provision Sync Error (Attempt {retry_count}): {e}\n{error_trace}")
            
            if retry_count >= max_retries:
                logger.error("Provision Sync: Max retries exceeded.")
                stop_event.set()
                try: data_queue.put(None, timeout=1)
                except: pass
                raise e

def _provision_sync_consumer(app, data_queue, stop_event, total_to_sync, data_type, shared_state, target_model=None):
    """Consumer thread: Processes rows and updates shared progress for resume capability."""
    try:
        with app.app_context():
            current_time = datetime.utcnow()
            while True:
                try:
                    rows = data_queue.get(timeout=1)
                except queue.Empty:
                    if stop_event.is_set():
                        break
                    continue
                
                if rows is None:
                    break # EOF
                
                if stop_event.is_set():
                    break
                
                batch_data = []
                for row in rows:
                    batch_data.append({
                        'division': row.get('division'),
                        'group_name': row.get('group'),
                        'location': row.get('location'),
                        'branch_id': row.get('branch_id'),
                        'branch_type': row.get('branch_type'),
                        'branch_status': row.get('branch_status'),
                        'business_head_name': row.get('business_head_name'),
                        'business_head_emp_code': row.get('business_head_emp_code'),
                        'provision_mode': row.get('provision_mode'),
                        'provision_mode_filter': row.get('provision_mode_filter'),
                        'purity': row.get('purity'),
                        'classification': row.get('classification'),
                        'sub_classification': row.get('sub_classification'),
                        'section': row.get('section'),
                        'type': row.get('type'),
                        'make': row.get('make'),
                        'collection': row.get('collection'),
                        'master_collection': row.get('master_collection'),
                        'sub_section': row.get('sub_section'),
                        'gender': row.get('gender'),
                        'wide_range': row.get('wide_range'),
                        'range_weight': row.get('range_weight'),
                        'size': row.get('size'),
                        'screw_type': row.get('screw_type'),
                        'division_id': row.get('division_id'),
                        'group_id': row.get('group_id'),
                        'purity_id': row.get('purity_id'),
                        'classification_id': row.get('classification_id'),
                        'sub_classification_id': row.get('sub_classification_id'),
                        'section_id': row.get('section_id'),
                        'type_id': row.get('type_id'),
                        'make_id': row.get('make_id'),
                        'collection_id': row.get('collection_id'),
                        'master_collection_id': row.get('master_collection_id'),
                        'sub_section_id': row.get('sub_section_id'),
                        'wide_range_id': row.get('wide_range_id'),
                        'gender_id': row.get('gender_id'),
                        'size_id': row.get('size_id'),
                        'screw_type_id': row.get('screw_type_id'),
                        'prov_pieces': row.get('prov_pieces'),
                        'prov_gr_wt': row.get('prov_gr_wt'),
                        'prov_amount': row.get('prov_amount'),
                        'stock_qty': row.get('stock_qty'),
                        'stock_gr_wt': row.get('stock_gr_wt'),
                        'stock_amount': row.get('stock_amount'),
                        'in_shop_pcs': row.get('in_shop_pcs'),
                        'in_shop_wt': row.get('in_shop_wt'),
                        'in_shop_amt': row.get('in_shop_amt'),
                        'not_in_shop': row.get('not_in_shop'),
                        'in_transit': row.get('in_transit'),
                        'order_only': row.get('order_only'),
                        'req_only': row.get('req_only'),
                        'in_transit_wt': row.get('in_transit_wt'),
                        'order_only_wt': row.get('order_only_wt'),
                        'not_in_shop_wt': row.get('not_in_shop_wt'),
                        'refill_from_qty': row.get('refill_from_qty'),
                        'refill_to_qty': row.get('refill_to_qty'),
                        'refill_from_wt': row.get('refill_from_wt'),
                        'refill_to_wt': row.get('refill_to_wt'),
                        'prov_type_filter': row.get('prov_type_filter'),
                        'short_pcs': row.get('short_pcs'),
                        'short_gr_wt': row.get('short_gr_wt'),
                        'short_amt': row.get('short_amt'),
                        'short_percent': row.get('short_percent'),
                        'excess_pcs': row.get('excess_pcs'),
                        'excess_gr_weight': row.get('excess_gr_weight'),
                        'excess_amt': row.get('excess_amt'),
                        'not_in_prov_pcs': row.get('not_in_prov_pcs'),
                        'not_in_prov_gr_weight': row.get('not_in_prov_gr_weight'),
                        'not_in_prov_amt': row.get('not_in_prov_amt'),
                        'prov_type': row.get('prov_type'),
                        'state': row.get('state'),
                        'snapshot_date': row.get('last_updated_at') or current_time
                    })
                
                if target_model:
                    db.session.bulk_insert_mappings(target_model, batch_data)
                else:
                    db.session.bulk_insert_mappings(ProvisionStockRawSnapshot, batch_data)
                db.session.commit()
                
                shared_state['records_committed'] += len(rows)
                progress = 15 + int((shared_state['records_committed'] / total_to_sync) * 80)
                emit_sync_update('processing', f'Syncing... {shared_state["records_committed"]:,} / {total_to_sync:,} records...', progress, data_type)
            
            return shared_state['records_committed']
    except Exception as e:
        logger.error(f"Provision Sync Consumer Error: {e}")
        stop_event.set()
        raise e

def _prepare_provision_stock_sync():
    """Retry startup with a fresh source connection and clean staging transaction."""
    data_type = 'provision_stock_status'
    max_attempts = 3
    for attempt in range(1, max_attempts + 1):
        conn = None
        try:
            emit_sync_update(
                'processing',
                f'Preparing Provision & Stock Status Sync (Attempt {attempt}/{max_attempts})...',
                5, data_type,
            )
            conn = get_external_db_connection()
            with conn.cursor() as cursor:
                cursor.execute('SET statement_timeout = 0')
                cursor.execute('SELECT COUNT(*), SUM(prov_gr_wt) FROM ext_view.vw_prov_and_stock_size_level')
                source_stats = cursor.fetchone()
            emit_sync_update('processing', 'Preparing staging area...', 10, data_type)
            db.session.execute(text('TRUNCATE provision_stock_raw_staging'))
            db.session.commit()
            return source_stats[0], source_stats[1] or 0
        except Exception as error:
            db.session.rollback()
            logger.warning('Provision sync startup attempt %s/%s failed: %s', attempt, max_attempts, error)
            if attempt == max_attempts:
                raise RuntimeError(f'Provision sync startup failed after {max_attempts} attempts: {error}') from error
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    logger.warning('Could not close provision startup connection', exc_info=True)
        emit_sync_update(
            'processing',
            f'Provision sync startup failed; retrying in 5s (Attempt {attempt + 1}/{max_attempts})...',
            5, data_type,
        )
        time.sleep(5)


def sync_provision_stock_status_data_task() -> Dict[str, Any]:
    """
    Synchronizes Provision & Stock Status data using a parallelized Producer-Consumer model.
    This avoids SSL connection timeouts by keeping the connection active during inserts.
    """
    BATCH_SIZE = 20000  # Reduced batch size for more consistent performance
    DATA_TYPE = 'provision_stock_status'
    
    try:
        emit_sync_update('processing', 'Starting Async Provision & Stock Status Sync...', 5, DATA_TYPE)

        total_to_sync, source_sum_wt = _prepare_provision_stock_sync()
        logger.info(f"Provision Stock Sync: Source Total Count: {total_to_sync}, Source Sum Weight: {source_sum_wt}")

        start_time = time.time()
        # Initial query call moved inside producer for resumability
        
        # 4. Initialize Threads and Queue
        data_queue = queue.Queue(maxsize=5) # Pre-load 5 batches ahead for zero-wait inserting
        stop_event = threading.Event()
        shared_state = {'records_committed': 0}
        app = current_app._get_current_object()
        
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=2) as executor:
            # Note: Producer now handles its own connection and cursor for resumability
            producer_future = executor.submit(_provision_sync_producer, None, data_queue, stop_event, BATCH_SIZE, total_to_sync, shared_state)
            consumer_future = executor.submit(_provision_sync_consumer, app, data_queue, stop_event, total_to_sync, DATA_TYPE, shared_state, ProvisionStockRawStaging)
            
            total_records = consumer_future.result()
            producer_future.result()

        # 5. ATOMIC SWAP: Move from staging to main
        emit_sync_update('processing', 'Finalizing sync (Atomic swap)...', 95, DATA_TYPE)
        try:
            # We use raw SQL for the fastest possible copy operation
            # TRUNCATE is faster than DELETE for large tables and resists locking issues
            db.session.execute(text("TRUNCATE provision_stock_raw_snapshot"))
            
            # Copy all columns from staging to main. 
            # We explicitly exclude the 'id' column if it's serial to avoid sequence issues, 
            # but here both have the same structure. In PG, 'autoincrement' means serial.
            # It's safer to specify columns or use SELECT * EXCLUDING if both are identical.
            # Since they are IDENTICAL, SELECT * is fine as long as we don't mind IDs changing.
            copy_query = """
                INSERT INTO provision_stock_raw_snapshot 
                (division, "group", location, branch_id, branch_type, branch_status, business_head_name, 
                business_head_emp_code, state, provision_mode, provision_mode_filter, classification, 
                sub_classification, section, type, make, collection, master_collection, sub_section, 
                gender, wide_range, size, screw_type, division_id, group_id, purity_id, classification_id,
                sub_classification_id, section_id, type_id, make_id, collection_id, master_collection_id,
                sub_section_id, wide_range_id, gender_id, size_id, screw_type_id,
                prov_type, purity, range_weight, prov_pieces,
                prov_gr_wt, prov_amount, stock_qty, stock_gr_wt, stock_amount, in_shop_pcs, in_shop_wt, 
                in_shop_amt, not_in_shop, in_transit, order_only, req_only, in_transit_wt, order_only_wt, 
                not_in_shop_wt, refill_from_qty, refill_to_qty, refill_from_wt, refill_to_wt, 
                short_pcs, short_gr_wt, short_amt, short_percent, excess_pcs, excess_gr_weight, 
                excess_amt, not_in_prov_pcs, not_in_prov_gr_weight, not_in_prov_amt, prov_type_filter, 
                snapshot_date)
                SELECT 
                division, "group", location, branch_id, branch_type, branch_status, business_head_name, 
                business_head_emp_code, state, provision_mode, provision_mode_filter, classification, 
                sub_classification, section, type, make, collection, master_collection, sub_section, 
                gender, wide_range, size, screw_type, division_id, group_id, purity_id, classification_id,
                sub_classification_id, section_id, type_id, make_id, collection_id, master_collection_id,
                sub_section_id, wide_range_id, gender_id, size_id, screw_type_id,
                prov_type, purity, range_weight, prov_pieces,
                prov_gr_wt, prov_amount, stock_qty, stock_gr_wt, stock_amount, in_shop_pcs, in_shop_wt, 
                in_shop_amt, not_in_shop, in_transit, order_only, req_only, in_transit_wt, order_only_wt, 
                not_in_shop_wt, refill_from_qty, refill_to_qty, refill_from_wt, refill_to_wt, 
                short_pcs, short_gr_wt, short_amt, short_percent, excess_pcs, excess_gr_weight, 
                excess_amt, not_in_prov_pcs, not_in_prov_gr_weight, not_in_prov_amt, prov_type_filter, 
                snapshot_date
                FROM provision_stock_raw_staging;
            """
            db.session.execute(text(copy_query))
            
            # Clean up staging table to save space
            db.session.execute(text("TRUNCATE provision_stock_raw_staging"))
            db.session.commit()
            
            logger.info("Atomic swap completed successfully.")
        except Exception as swap_error:
            db.session.rollback()
            logger.error(f"Atomic swap failed: {swap_error}")
            raise Exception(f"Finalizing sync failed: {swap_error}")

        # 6. Post-Sync Validation
        local_stats = db.session.query(
            db.func.count(ProvisionStockRawSnapshot.id),
            db.func.sum(ProvisionStockRawSnapshot.prov_gr_wt)
        ).first()
        
        local_count = local_stats[0] or 0
        local_sum_wt = float(local_stats[1] or 0)
        
        # Determine success vs discrepancy
        count_matched = (local_count == total_to_sync)
        # Using a small epsilon for float/decimal comparison if necessary, but here we expect exact match or identifiable loss
        sum_matched = (abs(float(local_sum_wt) - float(source_sum_wt)) < 0.001)

        snapshot_date = db.session.query(db.func.max(ProvisionStockRawSnapshot.snapshot_date)).scalar()
        sync_metadata = {
            'snapshot_version': snapshot_date.isoformat() if snapshot_date else None,
            'sync_time': snapshot_date.strftime('%d, %I:%M %p') if snapshot_date else '',
            'validation_passed': count_matched and sum_matched,
        }
        if count_matched and sum_matched:
            emit_sync_update('success', f'Sync completed & validated! {total_records:,} records updated.', 100, DATA_TYPE, metadata=sync_metadata)
        else:
            warn_msg = f"Sync finished with DISCREPANCY! Source: {total_to_sync} rows / {source_sum_wt} wt. Local: {local_count} rows / {local_sum_wt} wt."
            logger.warning(warn_msg)
            emit_sync_update('success', f'Sync finished with validation warnings. Please check logs.', 100, DATA_TYPE, metadata=sync_metadata)

        return {"status": "success", "count": total_records, "validation": {"match": count_matched and sum_matched}}

    except Exception as e:
        db.session.rollback()
        error_msg = str(e)
        logger.error(f"ProvisionStockStatus Async Sync Error: {error_msg}")
        emit_sync_update('error', f'Sync failed: {error_msg}', 0, DATA_TYPE)
        return {"status": "error", "message": error_msg}



SIZE_LEVEL_NIP_BARCODE_COLUMNS = (
    'location', 'division', 'group_name', 'purity', 'classification',
    'sub_classification', 'make', 'master_collection', 'collection',
    'sub_section', 'section', 'type', 'gender', 'wide_range', 'size',
    'screw_type', 'weight', 'pieces', 'barcode_no', 'gross_wt', 'prov_type',
    'prov_type_filter', 'design_no', 'design_uid', 'branch_id', 'division_id', 'group_id',
    'purity_id', 'classification_id', 'sub_classification_id', 'make_id',
    'master_collection_id', 'collection_id', 'sub_section_id', 'section_id',
    'type_id', 'gender_id', 'wide_range_id', 'size_id', 'screw_type_id',
    'design_id', 'last_updated_at', 'uid', 'is_nip',
    'item_definition_id', 'is_to_be_replaced', 'branch_type',
)


def sync_size_level_nip_barcode_task() -> Dict[str, Any]:
    """Atomically refresh barcode-level NIP data from the external view."""
    data_type = 'size_level_nip_barcode'
    batch_size = 50000
    max_attempts = 3
    retry_delay_seconds = 5
    quoted_columns = ', '.join(f'"{column}"' for column in SIZE_LEVEL_NIP_BARCODE_COLUMNS)

    for attempt in range(1, max_attempts + 1):
        conn = None
        try:
            emit_sync_update(
                'processing',
                f'Starting Size Level NIP Barcode Sync (Attempt {attempt}/{max_attempts})...',
                5,
                data_type,
            )
            conn = get_external_db_connection()

            with conn.cursor() as count_cursor:
                count_cursor.execute('SET statement_timeout = 0')
                count_cursor.execute('SELECT COUNT(*) FROM ext_view.vw_size_level_nip_barcode_data')
                total_records = count_cursor.fetchone()[0]

            conn.close()
            conn = None

            if not total_records:
                raise ValueError('External view returned no records; existing snapshot was preserved.')

            db.session.execute(text('TRUNCATE size_level_nip_barcode_staging'))
            db.session.commit()

            synced_records = 0
            snapshot_date = datetime.utcnow()
            for offset in range(0, total_records, batch_size):
                page_conn = None
                rows = []
                try:
                    page_conn = get_external_db_connection()
                    with page_conn.cursor(cursor_factory=RealDictCursor) as page_cursor:
                        page_cursor.execute('SET statement_timeout = 0')
                        page_cursor.execute(
                            f'SELECT {quoted_columns} '
                            'FROM ext_view.vw_size_level_nip_barcode_data '
                            'ORDER BY "uid" '
                            'LIMIT %s OFFSET %s',
                            (batch_size, offset),
                        )
                        rows = page_cursor.fetchall()
                finally:
                    if page_conn:
                        page_conn.close()

                if not rows:
                    break

                mappings = [
                    {
                        **{column: row.get(column) for column in SIZE_LEVEL_NIP_BARCODE_COLUMNS},
                        'design_uid': str(row['design_uid']).strip() if row.get('design_uid') is not None else None,
                        'snapshot_date': snapshot_date,
                    }
                    for row in rows
                ]
                db.session.bulk_insert_mappings(SizeLevelNIPBarcodeStaging, mappings)
                db.session.commit()

                synced_records += len(rows)
                progress = 10 + int((synced_records / total_records) * 80)
                emit_sync_update(
                    'processing',
                    f'Syncing barcode data... {synced_records:,} / {total_records:,} records',
                    min(progress, 90),
                    data_type,
                )

            if synced_records != total_records:
                raise ValueError(
                    f'Incomplete staging data: expected {total_records:,}, received {synced_records:,}.'
                )

            staging_stats = db.session.execute(text('''
                SELECT
                    COUNT(*) AS total_rows,
                    COUNT(DISTINCT uid) AS distinct_uids,
                    COUNT(*) FILTER (WHERE uid IS NULL OR uid = '') AS missing_uids
                FROM size_level_nip_barcode_staging
            ''')).one()
            if staging_stats.distinct_uids != total_records or staging_stats.missing_uids:
                raise ValueError(
                    'Pagination validation failed: '
                    f'{staging_stats.distinct_uids:,} distinct UIDs and '
                    f'{staging_stats.missing_uids:,} missing UIDs in '
                    f'{staging_stats.total_rows:,} staged rows.'
                )

            copy_columns = f'{quoted_columns}, snapshot_date'
            emit_sync_update('processing', 'Finalizing Size Level NIP Barcode Sync...', 95, data_type)
            db.session.execute(text('TRUNCATE size_level_nip_barcode_snapshot'))
            db.session.execute(text(
                f'INSERT INTO size_level_nip_barcode_snapshot ({copy_columns}) '
                f'SELECT {copy_columns} FROM size_level_nip_barcode_staging'
            ))
            db.session.execute(text('TRUNCATE size_level_nip_barcode_staging'))
            db.session.commit()

            emit_sync_update(
                'success',
                f'Size Level NIP Barcode Sync completed: {synced_records:,} records.',
                100,
                data_type,
            )
            return {'status': 'success', 'count': synced_records}
        except Exception as error:
            db.session.rollback()
            error_message = str(error)
            logger.error(
                f'Size Level NIP Barcode Sync failed '
                f'(Attempt {attempt}/{max_attempts}): {error_message}'
            )

            if attempt == max_attempts:
                emit_sync_update(
                    'error',
                    f'Sync failed after {max_attempts} attempts: {error_message}',
                    0,
                    data_type,
                )
                return {'status': 'error', 'message': error_message}

            emit_sync_update(
                'processing',
                f'Sync failed; retrying in {retry_delay_seconds}s '
                f'({attempt}/{max_attempts})...',
                0,
                data_type,
            )
            time.sleep(retry_delay_seconds)
        finally:
            if conn:
                try:
                    conn.close()
                except Exception as connection_close_error:
                    logger.warning(
                        f'Failed to close Size Level NIP Barcode connection: {connection_close_error}'
                    )


def sync_qc_delayed_data_task() -> Dict[str, Any]:
    """Refresh the QC snapshot, retrying source serialization failures."""
    data_type = 'qc_delayed'
    max_attempts = 3
    for attempt in range(1, max_attempts + 1):
        try:
            return _sync_qc_delayed_attempt(data_type)
        except Exception as exc:
            db.session.rollback()
            if isinstance(exc, psycopg2.errors.SerializationFailure) and attempt < max_attempts:
                message = (f'QC Pending source read canceled (attempt {attempt}/{max_attempts}). '
                           'Restarting the sync in 5 seconds.')
                logger.warning('%s %s', message, exc)
                emit_sync_update('processing', message, 5, data_type)
                time.sleep(5)
                continue

            error_msg = str(exc)
            logger.error('QC Delayed sync failed on attempt %s/%s: %s', attempt, max_attempts, error_msg)
            emit_sync_update('error', f'Sync failed: {error_msg}', 0, data_type)
            return {'status': 'error', 'message': error_msg}


def _sync_qc_delayed_attempt(data_type):
    conn = None
    try:
        emit_sync_update('processing', 'Starting QC Delayed Sync...', 5, data_type)
        conn = get_external_db_connection()
        conn.set_session(readonly=True, autocommit=False)
        with conn.cursor() as settings_cursor:
            settings_cursor.execute("SET LOCAL statement_timeout = 0")
            settings_cursor.execute("SELECT ext_view_v2.set_view_mode('Pending')")
        
        emit_sync_update('processing', 'Fetching QC data from Azure...', 20, data_type)
        query = """
            WITH qc_base AS MATERIALIZED (
                SELECT
                    vod.order_id,
                    vqd.qc_ro_name AS Office,
                    vopd.make_owner,
                    vopd.collection_owner,
                    vopd.collection,
                    vod.supplier AS supplier,
                    1 AS pieces,
                    COALESCE(vod.barcoded_weight, vod.required_weight) AS weight,
                    COALESCE(vqd.qc_status_name, 'Pending') AS qc_completion_status,
                    vqd.qc_request_no,
                    vqd.qc_date,
                    vqd.qc_received_delivery_challan,
                    vqd.receipt_no,
                    vqd.qc_received_on,
                    vod.cancelled_on
                FROM ext_view.vw_order_details vod
                INNER JOIN ext_view.vw_order_product_details vopd
                    ON vopd.order_id = vod.order_id
                LEFT JOIN ext_view_v2.vw_order_qc_details vqd
                    ON vqd.order_id = vod.order_id
                LEFT JOIN ext_view.vw_order_supplier_invoice_summary vosis
                    ON vosis.order_id = vod.order_id
                WHERE vqd.qc_received_on IS NOT NULL
                  AND vqd.qc_received_on < CURRENT_DATE - INTERVAL '3 days'
                  AND COALESCE(vqd.qc_status_name, 'Pending') = 'Pending'
            )
            SELECT
                order_id,
                Office,
                make_owner,
                collection_owner,
                collection,
                supplier,
                pieces,
                weight,
                qc_completion_status,
                qc_request_no,
                qc_date,
                qc_received_delivery_challan,
                receipt_no,
                qc_received_on,
                cancelled_on
            FROM qc_base
            WHERE cancelled_on IS NULL;
        """
        
        start_time = time.monotonic()
        batch_size = 30_000
        loaded = 0
        logger.info('QC Delayed: opening source cursor with %s-row batches.', batch_size)
        with conn.cursor(name='qc_delayed_sync', cursor_factory=RealDictCursor) as cur:
            cur.execute(query)
            rows = cur.fetchmany(batch_size)
            logger.info('QC Delayed: fetched first %s rows in %.2f seconds.',
                        len(rows), time.monotonic() - start_time)

            db.session.execute(text("SET LOCAL lock_timeout = '15s'"))
            db.session.execute(text(
                f'LOCK TABLE "{QCDelayedSnapshot.__tablename__}" IN SHARE ROW EXCLUSIVE MODE'
            ))
            snapshot_date = date.today()
            db.session.query(QCDelayedSnapshot).delete(synchronize_session=False)
            while rows:
                records = []
                for row in rows:
                    records.append({
                        'order_id': row.get('order_id'),
                        'office': row.get('office'),
                        'make_owner': row.get('make_owner'),
                        'collection_owner': row.get('collection_owner'),
                        'collection': row.get('collection'),
                        'supplier': row.get('supplier'),
                        'pieces': row.get('pieces'),
                        'weight': row.get('weight'),
                        'qc_completion_status': row.get('qc_completion_status'),
                        'qc_request_no': row.get('qc_request_no'),
                        'qc_date': row.get('qc_date'),
                        'qc_received_delivery_challan': row.get('qc_received_delivery_challan'),
                        'receipt_no': row.get('receipt_no'),
                        'qc_received_on': row.get('qc_received_on'),
                        'snapshot_date': snapshot_date
                    })
                db.session.bulk_insert_mappings(QCDelayedSnapshot, records)
                loaded += len(rows)
                logger.info('QC Delayed: loaded %s rows, awaiting commit.', loaded)
                emit_sync_update('processing', f'Loaded {loaded:,} QC Delayed records. Importing in batches...',
                                 60, data_type)
                del records, rows
                rows = cur.fetchmany(batch_size)

        logger.info('QC Delayed: committing %s rows.', loaded)
        db.session.commit()
        logger.info('Synced %s QC Delayed rows in %.2f seconds.',
                    loaded, time.monotonic() - start_time)
        emit_sync_update('success', f'QC Delayed Sync completed! {loaded} records updated.', 100, data_type)
        return {"status": "success", "count": loaded}
    finally:
        if conn is not None:
            conn.close()

def sync_order_processing_pending_data_task():
    """Sync Order Processing Pending Report data from External Azure DB."""
    DATA_TYPE = 'order_processing_pending'
    conn = None
    start_time = time.monotonic()
    try:
        emit_sync_update('processing', 'Fetching data from external source...', 10, DATA_TYPE)
        conn = get_external_db_connection()
        if conn is None:
            raise RuntimeError('Could not establish connection to external database')
        conn.set_session(readonly=True, autocommit=False)
        with conn.cursor() as settings_cursor:
            settings_cursor.execute("SET LOCAL statement_timeout = 0")
        query = """
        SELECT 
            make_owner, collection_owner, collection, order_branch, party, po_date, po_number, 
            party, party_mobile_no, barcode_completion_date, barcoded_weight, 
            set_identifier, set_design_no, order_type, order_request_type, target_date, 
            pending_to_hallmark_issue_piece, pending_to_hallmark_issue_wt 
        FROM ext_view.vw_order_barcoding_completed_hm_issue_pending
        WHERE CURRENT_DATE - DATE(barcode_completion_date) > 1;
        """
        
        batch_size = 30_000
        loaded = 0
        logger.info('Order Processing Pending: opening source cursor with %s-row batches.', batch_size)
        with conn.cursor(name='order_processing_pending_sync') as cur:
            cur.execute(query)
            rows = cur.fetchmany(batch_size)
            logger.info('Order Processing Pending: fetched first %s rows in %.2f seconds.',
                        len(rows), time.monotonic() - start_time)
            if not rows:
                msg = 'No data found for Order Processing Pending Report'
                logger.warning(msg)
                emit_sync_update('success', msg, 100, DATA_TYPE)
                return {"status": "success", "message": msg, "count": 0}

            db.session.execute(text("SET LOCAL lock_timeout = '15s'"))
            db.session.execute(text(
                f'LOCK TABLE "{OrderProcessingPendingSnapshot.__tablename__}" IN SHARE ROW EXCLUSIVE MODE'
            ))
            snapshot_date = datetime.now()
            db.session.query(OrderProcessingPendingSnapshot).delete(synchronize_session=False)
            while rows:
                records = [
                    dict(
                        snapshot_date=snapshot_date,
                        make_owner=row[0],
                        collection_owner=row[1],
                        collection=row[2],
                        branch=row[3],
                        supplier=row[4],
                        po_date=row[5],
                        po_number=row[6],
                        # party (repeat) is row[7]
                        party_mobile_no=row[8],
                        barcode_completion_date=row[9],
                        barcoded_weight=row[10],
                        set_identifier=row[11],
                        set_design_no=row[12],
                        order_type=row[13],
                        order_request_type=row[14],
                        target_date=row[15],
                        pieces=row[16], # pending_to_hallmark_issue_piece
                        weight=row[17]  # pending_to_hallmark_issue_wt
                    )
                    for row in rows
                ]
                db.session.bulk_insert_mappings(OrderProcessingPendingSnapshot, records)
                loaded += len(rows)
                logger.info('Order Processing Pending: loaded %s rows, awaiting commit.', loaded)
                emit_sync_update('processing', f'Loaded {loaded:,} Order Processing Pending records. Importing in batches...',
                                 60, DATA_TYPE)
                del records, rows
                rows = cur.fetchmany(batch_size)

        logger.info('Order Processing Pending: committing %s rows.', loaded)
        db.session.commit()
        msg = f"Successfully synced {loaded} records in {time.monotonic() - start_time:.2f}s"
        logger.info(msg)
        emit_sync_update('success', msg, 100, DATA_TYPE)
        return {"status": "success", "message": msg, "count": loaded}
    except Exception as error:
        db.session.rollback()
        error_msg = str(error)
        logger.error('OrderProcessingPending sync error: %s', error_msg)
        emit_sync_update('error', f'Sync failed: {error_msg}', 0, DATA_TYPE)
        return {"status": "error", "message": error_msg}
    finally:
        if conn:
            conn.close()


def sync_hm_completed_return_data_task():
    DATA_TYPE = 'hm_return_pending'
    start_time = time.monotonic()
    conn = None
    try:
        emit_sync_update('processing', 'Connecting to external database...', 10, DATA_TYPE)
        conn = get_external_db_connection()
        conn.set_session(readonly=True, autocommit=False)
        with conn.cursor() as settings_cursor:
            settings_cursor.execute("SET LOCAL statement_timeout = 0")
        query = """
        SELECT
            make_owner, collection_owner, collection, order_branch, party, po_date, po_number,
            order_type, order_request_type, party_mobile_no, barcode_completion_date,
            barcoded_weight, set_identifier, set_design_no, hm_request_no, hm_ro,
            hallmark_agent, hm_agent_email, hm_agent_pnone_no, hm_completed_at,
            hm_agent_invoice_receipt_no, hm_agent_invoice_receipt_date, net_weight,
            gross_weight, stone_weight, pending_to_hm_recipt_return_piece,
            pending_to_hm_recipt_return_wt, logistic_mobile_no, logistic_date, vehicle_no
        FROM ext_view.vw_hm_completed_return_pending
        WHERE CURRENT_DATE - DATE(hm_completed_at) > 1;
        """
        
        batch_size = 30_000
        loaded = 0
        logger.info('HM Completed Return: opening source cursor with %s-row batches.', batch_size)
        with conn.cursor(name='hm_completed_return_sync') as cur:
            cur.execute(query)
            rows = cur.fetchmany(batch_size)
            logger.info('HM Completed Return: fetched first %s rows in %.2f seconds.',
                        len(rows), time.monotonic() - start_time)
            if not rows:
                emit_sync_update('success', 'Successfully synced 0 records', 100, DATA_TYPE)
                return {"status": "success", "count": 0}

            db.session.execute(text("SET LOCAL lock_timeout = '15s'"))
            db.session.execute(text(
                f'LOCK TABLE "{HMCompletedReturnSnapshot.__tablename__}" IN SHARE ROW EXCLUSIVE MODE'
            ))
            snapshot_date = datetime.now()
            db.session.query(HMCompletedReturnSnapshot).delete(synchronize_session=False)
            while rows:
                records = [
                    dict(
                        snapshot_date=snapshot_date,
                        make_owner=row[0],
                        collection_owner=row[1],
                        collection=row[2],
                        order_branch=row[3],
                        supplier=row[4],
                        po_date=row[5],
                        po_number=row[6],
                        order_type=row[7],
                        order_request_type=row[8],
                        party_mobile_no=row[9],
                        set_identifier=row[12],
                        set_design_no=row[13],
                        hm_ro=row[15],
                        hallmark_agent=row[16],
                        hm_agent_email=row[17],
                        hm_agent_pnone_no=row[18],
                        hm_completed_date=row[19],
                        hm_agent_invoice_receipt_no=row[20],
                        hm_agent_invoice_receipt_date=row[21],
                        net_weight=row[22],
                        gross_weight=row[23],
                        stone_weight=row[24],
                        pieces=row[25],
                        weight=row[26],
                        logistic_mobile_no=row[27],
                        logistic_date=row[28],
                        vehicle_no=row[29]
                    )
                    for row in rows
                ]
                db.session.bulk_insert_mappings(HMCompletedReturnSnapshot, records)
                loaded += len(rows)
                logger.info('HM Completed Return: loaded %s rows, awaiting commit.', loaded)
                emit_sync_update('processing', f'Loaded {loaded:,} HM Completed Return records. Importing in batches...',
                                 60, DATA_TYPE)
                del records, rows
                rows = cur.fetchmany(batch_size)

        logger.info('HM Completed Return: committing %s rows.', loaded)
        db.session.commit()
        logger.info('Synced %s HM Completed Return rows in %.2f seconds.',
                    loaded, time.monotonic() - start_time)
        emit_sync_update('success', f'Successfully synced {loaded} records', 100, DATA_TYPE)
        return {"status": "success", "count": loaded}
    except Exception as error:
        db.session.rollback()
        error_msg = str(error)
        logger.error('HMCompletedReturn sync error: %s', error_msg)
        emit_sync_update('error', error_msg, 0, DATA_TYPE)
        return {"status": "error", "message": error_msg}
    finally:
        if conn:
            conn.close()


def sync_supplier_hm_issue_data_task():
    DATA_TYPE = 'supplier_hm_issue'
    start_time = time.monotonic()
    conn = None
    try:
        emit_sync_update('processing', 'Connecting to external database...', 10, DATA_TYPE)
        conn = get_external_db_connection()
        conn.set_session(readonly=True, autocommit=False)
        with conn.cursor() as settings_cursor:
            settings_cursor.execute("SET LOCAL statement_timeout = 0")
        query = """
        SELECT 
            make_owner, collection_owner, collection, order_branch, party, po_date, po_number, 
            order_type, order_request_type, party_mobile_no, 
            barcode_completion_date, barcoded_weight, set_identifier, set_design_no, 
            target_date, hm_ro, hallmark_agent, hm_agent_email, hm_agent_pnone_no, 
            hm_issue_receipt_no, hm_issue_receipt_date, net_weight, gross_weight, 
            stone_weight, business_head_name, hm_receipt_pending_pcs, hm_receipt_pending_wt
        FROM ext_view.vw_supplier_hm_issue_completed_hm_receipt_pending
        WHERE CURRENT_DATE - DATE(hm_issue_receipt_date) > 1
        """
        
        batch_size = 30_000
        loaded = 0
        logger.info('Supplier HM Issue: opening source cursor with %s-row batches.', batch_size)
        with conn.cursor(name='supplier_hm_issue_sync') as cur:
            cur.execute(query)
            rows = cur.fetchmany(batch_size)
            logger.info('Supplier HM Issue: fetched first %s rows in %.2f seconds.',
                        len(rows), time.monotonic() - start_time)
            if rows:
                db.session.execute(text("SET LOCAL lock_timeout = '15s'"))
                db.session.execute(text(
                    f'LOCK TABLE "{SupplierHMIssueSnapshot.__tablename__}" IN SHARE ROW EXCLUSIVE MODE'
                ))
                snapshot_date = datetime.now()
                db.session.query(SupplierHMIssueSnapshot).delete(synchronize_session=False)
                while rows:
                    records = [
                        dict(
                            snapshot_date=snapshot_date,
                            make_owner=row[0],
                            collection_owner=row[1],
                            collection=row[2],
                            order_branch=row[3],
                            supplier=row[4],
                            po_date=row[5],
                            po_number=row[6],
                            order_type=row[7],
                            order_request_type=row[8],
                            party_mobile_no=row[9],
                            barcode_completion_date=row[10],
                            barcoded_weight=row[11],
                            set_identifier=row[12],
                            set_design_no=row[13],
                            target_date=row[14],
                            hm_ro=row[15],
                            hallmark_agent=row[16],
                            hm_agent_email=row[17],
                            hm_agent_pnone_no=row[18],
                            hm_issue_receipt_no=row[19],
                            hm_issue_receipt_date=row[20],
                            net_weight=row[21],
                            gross_weight=row[22],
                            stone_weight=row[23],
                            business_head_name=row[24],
                            pieces=row[25] # hm_receipt_pending_pcs
                        )
                        for row in rows
                    ]
                    db.session.bulk_insert_mappings(SupplierHMIssueSnapshot, records)
                    loaded += len(rows)
                    logger.info('Supplier HM Issue: loaded %s rows, awaiting commit.', loaded)
                    emit_sync_update('processing', f'Loaded {loaded:,} Supplier HM Issue records. Importing in batches...',
                                     60, DATA_TYPE)
                    del records, rows
                    rows = cur.fetchmany(batch_size)

        if loaded:
            logger.info('Supplier HM Issue: committing %s rows.', loaded)
            db.session.commit()
        duration = time.monotonic() - start_time
        msg = f"Successfully synced {loaded} records in {duration:.2f}s"
        logger.info(msg)
        emit_sync_update('success', msg, 100, DATA_TYPE)
        return {"status": "success", "count": loaded, "duration": duration}
    except Exception as error:
        db.session.rollback()
        error_msg = f'Sync failed: {error}'
        logger.error(error_msg)
        emit_sync_update('error', error_msg, 0, DATA_TYPE)
        return {"status": "error", "message": error_msg}
    finally:
        if conn:
            conn.close()


def sync_hm_return_qc_issue_data_task():
    DATA_TYPE = 'hm_qc_issue_pending'
    start_time = time.monotonic()
    conn = None
    try:
        emit_sync_update('processing', 'Connecting to external database...', 10, DATA_TYPE)
        conn = get_external_db_connection()
        conn.set_session(readonly=True, autocommit=False)
        with conn.cursor() as settings_cursor:
            settings_cursor.execute("SET LOCAL statement_timeout = 0")
        query = """
        SELECT 
            make_owner, collection_owner, collection, order_branch, party, po_date, po_number, 
            order_type, order_request_type, party_mobile_no, barcode_completion_date, 
            barcoded_weight, set_identifier, set_design_no, target_date, 
            hm_request_no, hm_ro, hallmark_agent, hm_agent_email, hm_agent_pnone_no, 
            hm_completed_at, hm_agent_invoice_receipt_no, hm_agent_invoice_receipt_date, 
            net_weight, gross_weight, stone_weight, pending_to_final_qc_issue_pcs, 
            pending_to_final_qc_issue_weight 
        FROM ext_view.vw_hm_return_received_qc_issue_pending
        WHERE CURRENT_DATE - DATE(hm_agent_invoice_receipt_date) > 1
        """
        
        batch_size = 30_000
        loaded = 0
        logger.info('HM Return QC Issue: opening source cursor with %s-row batches.', batch_size)
        with conn.cursor(name='hm_return_qc_issue_sync') as cur:
            cur.execute(query)
            rows = cur.fetchmany(batch_size)
            logger.info('HM Return QC Issue: fetched first %s rows in %.2f seconds.',
                        len(rows), time.monotonic() - start_time)
            if not rows:
                emit_sync_update('success', 'Successfully synced 0 records', 100, DATA_TYPE)
                return {"status": "success", "count": 0}

            db.session.execute(text("SET LOCAL lock_timeout = '15s'"))
            db.session.execute(text(
                f'LOCK TABLE "{HMReturnQCIssueSnapshot.__tablename__}" IN SHARE ROW EXCLUSIVE MODE'
            ))
            snapshot_date = datetime.now()
            db.session.query(HMReturnQCIssueSnapshot).delete(synchronize_session=False)
            while rows:
                records = [
                    dict(
                        snapshot_date=snapshot_date,
                        make_owner=row[0],
                        collection_owner=row[1],
                        collection=row[2],
                        order_branch=row[3],
                        party=row[4],
                        po_date=row[5],
                        po_number=row[6],
                        order_type=row[7],
                        order_request_type=row[8],
                        party_mobile_no=row[9],
                        barcode_completion_date=row[10],
                        barcoded_weight=row[11],
                        set_identifier=row[12],
                        set_design_no=row[13],
                        target_date=row[14],
                        hm_request_no=row[15],
                        hm_ro=row[16],
                        hallmark_agent=row[17],
                        hm_agent_email=row[18],
                        hm_agent_pnone_no=row[19],
                        hm_completed_at=row[20],
                        hm_agent_invoice_receipt_no=row[21],
                        hm_agent_invoice_receipt_date=row[22],
                        net_weight=row[23],
                        gross_weight=row[24],
                        stone_weight=row[25],
                        pieces=row[26], # pending_to_final_qc_issue_pcs
                        weight=row[27]   # pending_to_final_qc_issue_weight
                    )
                    for row in rows
                ]
                db.session.bulk_insert_mappings(HMReturnQCIssueSnapshot, records)
                loaded += len(rows)
                logger.info('HM Return QC Issue: loaded %s rows, awaiting commit.', loaded)
                emit_sync_update('processing', f'Loaded {loaded:,} HM Return QC Issue records. Importing in batches...',
                                 60, DATA_TYPE)
                del records, rows
                rows = cur.fetchmany(batch_size)

        logger.info('HM Return QC Issue: committing %s rows.', loaded)
        db.session.commit()
        logger.info('Synced %s HM Return QC Issue rows in %.2f seconds.',
                    loaded, time.monotonic() - start_time)
        emit_sync_update('success', f'Successfully synced {loaded} records', 100, DATA_TYPE)
        return {"status": "success", "count": loaded}
    except Exception as error:
        db.session.rollback()
        error_msg = str(error)
        logger.error('HMReturnQCIssue sync error: %s', error_msg)
        emit_sync_update('error', error_msg, 0, DATA_TYPE)
        return {"status": "error", "message": error_msg}
    finally:
        if conn:
            conn.close()


def sync_supplier_qc_issue_receipt_pending_data_task():
    DATA_TYPE = 'supplier_qc_issue_receipt_pending'
    start_time = time.monotonic()
    conn = None
    try:
        emit_sync_update('processing', 'Connecting to external database...', 10, DATA_TYPE)
        conn = get_external_db_connection()
        conn.set_session(readonly=True, autocommit=False)
        with conn.cursor() as settings_cursor:
            settings_cursor.execute("SET LOCAL statement_timeout = 0")
        query = """
        SELECT 
            make_owner, collection_owner, collection, order_branch, '' business_head_name, 
            party, po_date, po_number, order_type, order_request_type, 
            party_mobile_no, barcode_completion_date, barcoded_weight, 
            set_identifier, set_design_no, target_date, hm_request_no, 
            hm_ro, hallmark_agent, hm_agent_email, hm_agent_pnone_no, 
            hm_completed_at, qc_issue_receipt_no, qc_issue_receipt_date, 
            qc_ro, qc_ro_incharge, net_weight, gross_weight, stone_weight, 
            qc_pending_to_receipt_pcs, qc_pending_to_receipt_wt, po_number as order_no, set_design_no as design_no
        FROM ext_view.vw_supplier_qc_issue_completed_receipt_pending
        WHERE CURRENT_DATE - DATE(qc_issue_receipt_date) > 1;
        """
        
        batch_size = 30_000
        loaded = 0
        logger.info('Supplier QC Issue Receipt Pending: opening source cursor with %s-row batches.', batch_size)
        with conn.cursor(name='supplier_qc_issue_receipt_pending_sync') as cur:
            cur.execute(query)
            rows = cur.fetchmany(batch_size)
            logger.info('Supplier QC Issue Receipt Pending: fetched first %s rows in %.2f seconds.',
                        len(rows), time.monotonic() - start_time)
            if not rows:
                emit_sync_update('success', 'Successfully synced 0 records', 100, DATA_TYPE)
                return {"status": "success", "count": 0}

            db.session.execute(text("SET LOCAL lock_timeout = '15s'"))
            db.session.execute(text(
                f'LOCK TABLE "{SupplierQCIssueReceiptPendingSnapshot.__tablename__}" IN SHARE ROW EXCLUSIVE MODE'
            ))
            snapshot_date = datetime.now()
            db.session.query(SupplierQCIssueReceiptPendingSnapshot).delete(synchronize_session=False)
            while rows:
                records = [
                    dict(
                        snapshot_date=snapshot_date,
                        make_owner=row[0],
                        collection_owner=row[1],
                        collection=row[2],
                        order_branch=row[3],
                        business_head_name=row[4],
                        party=row[5],
                        po_date=row[6],
                        po_number=row[7],
                        order_type=row[8],
                        order_request_type=row[9],
                        party_mobile_no=row[10],
                        barcode_completion_date=row[11],
                        barcoded_weight=row[12],
                        set_identifier=row[13],
                        set_design_no=row[14],
                        target_date=row[15],
                        hm_request_no=row[16],
                        hm_ro=row[17],
                        hallmark_agent=row[18],
                        hm_agent_email=row[19],
                        hm_agent_pnone_no=row[20],
                        hm_completed_at=row[21],
                        qc_issue_receipt_no=row[22],
                        qc_issue_receipt_date=row[23],
                        qc_ro=row[24],
                        qc_ro_incharge=row[25],
                        net_weight=row[26],
                        gross_weight=row[27],
                        stone_weight=row[28],
                        pieces=row[29], # qc_pending_to_receipt_pcs
                        weight=row[30],  # qc_pending_to_receipt_wt
                        order_no=row[31],
                        design_no=row[32]
                    )
                    for row in rows
                ]
                db.session.bulk_insert_mappings(SupplierQCIssueReceiptPendingSnapshot, records)
                loaded += len(rows)
                logger.info('Supplier QC Issue Receipt Pending: loaded %s rows, awaiting commit.', loaded)
                emit_sync_update('processing', f'Loaded {loaded:,} Supplier QC Issue Receipt Pending records. Importing in batches...',
                                 60, DATA_TYPE)
                del records, rows
                rows = cur.fetchmany(batch_size)

        logger.info('Supplier QC Issue Receipt Pending: committing %s rows.', loaded)
        db.session.commit()
        logger.info('Synced %s Supplier QC Issue Receipt Pending rows in %.2f seconds.',
                    loaded, time.monotonic() - start_time)
        emit_sync_update('success', f'Successfully synced {loaded} records', 100, DATA_TYPE)
        return {"status": "success", "count": loaded}
    except Exception as error:
        db.session.rollback()
        error_msg = str(error)
        logger.error('SupplierQCIssueReceiptPending sync error: %s', error_msg)
        emit_sync_update('error', error_msg, 0, DATA_TYPE)
        return {"status": "error", "message": error_msg}
    finally:
        if conn:
            conn.close()


def sync_qc_completed_invoice_pending_data_task():
    DATA_TYPE = 'qc_completed_invoice_pending'
    start_time = time.monotonic()
    conn = None
    try:
        emit_sync_update('processing', 'Connecting to external database...', 10, DATA_TYPE)
        conn = get_external_db_connection()
        conn.set_session(readonly=True, autocommit=False)
        with conn.cursor() as settings_cursor:
            settings_cursor.execute("SET LOCAL statement_timeout = 0")
        query = """
        SELECT 
            make_owner, make, collection_owner, collection, order_branch, business_head_name, 
            party, po_date, po_number, order_type, order_request_type, 
            party_mobile_no, barcode_completion_date, barcoded_weight, 
            set_identifier, set_design_no, target_date, qc_issue_receipt_no, 
            qc_issue_receipt_date, qc_ro, qc_ro_incharge, final_qc_receipt_no, 
            final_qc_receipt_date, net_weight, gross_weight, stone_weight, 
            invoice_ro, is_qc_completed, qc_completed_date, 
            is_rate_requisition_completed, is_invoiced, 
            purchase_invoice_rate_requisition_number, 
            pending_to_invoice_pcs, pending_to_invoice_wt, design_no
        FROM ext_view.vw_qc_completed_invoice_pending
        WHERE CURRENT_DATE - DATE(qc_completed_date) > 1
        """
        
        batch_size = 30_000
        loaded = 0
        logger.info('QC Completed Invoice Pending: opening source cursor with %s-row batches.', batch_size)
        with conn.cursor(name='qc_completed_invoice_pending_sync') as cur:
            cur.execute(query)
            rows = cur.fetchmany(batch_size)
            logger.info('QC Completed Invoice Pending: fetched first %s rows in %.2f seconds.',
                        len(rows), time.monotonic() - start_time)
            if not rows:
                emit_sync_update('success', 'Successfully synced 0 records', 100, DATA_TYPE)
                return {"status": "success", "count": 0}

            db.session.execute(text("SET LOCAL lock_timeout = '15s'"))
            db.session.execute(text(
                f'LOCK TABLE "{QCCompletedInvoicePendingSnapshot.__tablename__}" IN SHARE ROW EXCLUSIVE MODE'
            ))
            snapshot_date = datetime.now()
            db.session.query(QCCompletedInvoicePendingSnapshot).delete(synchronize_session=False)
            while rows:
                records = [
                    dict(
                        snapshot_date=snapshot_date,
                        make_owner=row[0],
                        make=row[1],
                        collection_owner=row[2],
                        collection=row[3],
                        order_branch=row[4],
                        business_head_name=row[5],
                        party=row[6],
                        po_date=row[7],
                        po_number=row[8],
                        order_type=row[9],
                        order_request_type=row[10],
                        party_mobile_no=row[11],
                        barcode_completion_date=row[12],
                        barcoded_weight=row[13],
                        set_identifier=row[14],
                        set_design_no=row[15],
                        target_date=row[16],
                        qc_issue_receipt_no=row[17],
                        qc_issue_receipt_date=row[18],
                        qc_ro=row[19],
                        qc_ro_incharge=row[20],
                        final_qc_receipt_no=row[21],
                        final_qc_receipt_date=row[22],
                        net_weight=row[23],
                        gross_weight=row[24],
                        stone_weight=row[25],
                        invoice_ro=row[26],
                        is_qc_completed=bool(row[27]) if row[27] is not None else False,
                        qc_completed_date=row[28],
                        is_rate_requisition_completed=bool(row[29]) if row[29] is not None else False,
                        is_invoiced=bool(row[30]) if row[30] is not None else False,
                        purchase_invoice_rate_requisition_number=row[31],
                        pieces=row[32], # pending_to_invoice_pcs
                        weight=row[33],  # pending_to_invoice_wt
                        design_no=row[34]
                    )
                    for row in rows
                ]
                db.session.bulk_insert_mappings(QCCompletedInvoicePendingSnapshot, records)
                loaded += len(rows)
                logger.info('QC Completed Invoice Pending: loaded %s rows, awaiting commit.', loaded)
                emit_sync_update('processing', f'Loaded {loaded:,} QC Completed Invoice Pending records. Importing in batches...',
                                 60, DATA_TYPE)
                del records, rows
                rows = cur.fetchmany(batch_size)

        logger.info('QC Completed Invoice Pending: committing %s rows.', loaded)
        db.session.commit()
        logger.info('Synced %s QC Completed Invoice Pending rows in %.2f seconds.',
                    loaded, time.monotonic() - start_time)
        emit_sync_update('success', f'Successfully synced {loaded} records', 100, DATA_TYPE)
        return {"status": "success", "count": loaded}
    except Exception as error:
        db.session.rollback()
        error_msg = str(error)
        logger.error('QCCompletedInvoicePending sync error: %s', error_msg)
        emit_sync_update('error', error_msg, 0, DATA_TYPE)
        return {"status": "error", "message": error_msg}
    finally:
        if conn:
            conn.close()


def sync_qc_completed_invoice_request_pending_data_task():
    DATA_TYPE = 'qc_completed_invoice_request_pending'
    start_time = time.monotonic()
    conn = None
    try:
        emit_sync_update('processing', 'Connecting to external database...', 10, DATA_TYPE)
        conn = get_external_db_connection()
        conn.set_session(readonly=True, autocommit=False)
        with conn.cursor() as settings_cursor:
            settings_cursor.execute("SET LOCAL statement_timeout = 0")
        query = """
        SELECT 
            order_id, order_no, qc_ro_id, qc_ro, qc_ro_incharge, qc_ro_incharge_email, 
            qc_ro_incharge_phone_no, make_owner, make, collection_owner, collection, 
            party, party_mobile_no, po_date, delivery_target_date, po_number, 
            order_type, order_request_type, design_no, set_identifier, set_design_no, 
            order_ro, order_branch, business_head_name, order_incharge_email, 
            order_incharge_phone_no, barcoded_weight, barcode_completion_date, 
            hm_completed_date, final_qc_receipt_no, final_qc_receipt_date, 
            qc_number, qc_completed_date, net_weight, gross_weight, stone_weight
        FROM ext_view.vw_qc_completed_invoice_request_pending
        """
        
        batch_size = 30_000
        loaded = 0
        logger.info('QC Completed Invoice Request Pending: opening source cursor with %s-row batches.', batch_size)
        with conn.cursor(name='qc_completed_invoice_request_pending_sync') as cur:
            cur.execute(query)
            rows = cur.fetchmany(batch_size)
            logger.info('QC Completed Invoice Request Pending: fetched first %s rows in %.2f seconds.',
                        len(rows), time.monotonic() - start_time)
            if not rows:
                emit_sync_update('success', 'Successfully synced 0 records', 100, DATA_TYPE)
                return {"status": "success", "count": 0}

            db.session.execute(text("SET LOCAL lock_timeout = '15s'"))
            db.session.execute(text(
                f'LOCK TABLE "{QCCompletedInvoiceRequestPendingSnapshot.__tablename__}" IN SHARE ROW EXCLUSIVE MODE'
            ))
            snapshot_date = datetime.now()
            db.session.query(QCCompletedInvoiceRequestPendingSnapshot).delete(synchronize_session=False)
            while rows:
                records = [
                    dict(
                        snapshot_date=snapshot_date,
                        order_id=row[0],
                        order_no=row[1],
                        qc_ro_id=row[2],
                        qc_ro=row[3],
                        qc_ro_incharge=row[4],
                        qc_ro_incharge_email=row[5],
                        qc_ro_incharge_phone_no=row[6],
                        make_owner=row[7],
                        make=row[8],
                        collection_owner=row[9],
                        collection=row[10],
                        party=row[11],
                        party_mobile_no=row[12],
                        po_date=row[13],
                        delivery_target_date=row[14],
                        po_number=row[15],
                        order_type=row[16],
                        order_request_type=row[17],
                        design_no=row[18],
                        set_identifier=row[19],
                        set_design_no=row[20],
                        order_ro=row[21],
                        order_branch=row[22],
                        business_head_name=row[23],
                        order_incharge_email=row[24],
                        order_incharge_phone_no=row[25],
                        barcoded_weight=row[26],
                        barcode_completion_date=row[27],
                        hm_completed_date=row[28],
                        final_qc_receipt_no=row[29],
                        final_qc_receipt_date=row[30],
                        qc_number=row[31],
                        qc_completed_date=row[32],
                        net_weight=row[33],
                        gross_weight=row[34],
                        stone_weight=row[35]
                    )
                    for row in rows
                ]
                db.session.bulk_insert_mappings(QCCompletedInvoiceRequestPendingSnapshot, records)
                loaded += len(rows)
                logger.info('QC Completed Invoice Request Pending: loaded %s rows, awaiting commit.', loaded)
                emit_sync_update('processing', f'Loaded {loaded:,} QC Completed Invoice Request Pending records. Importing in batches...',
                                 60, DATA_TYPE)
                del records, rows
                rows = cur.fetchmany(batch_size)

        logger.info('QC Completed Invoice Request Pending: committing %s rows.', loaded)
        db.session.commit()
        logger.info('Synced %s QC Completed Invoice Request Pending rows in %.2f seconds.',
                    loaded, time.monotonic() - start_time)
        emit_sync_update('success', f'Successfully synced {loaded} records', 100, DATA_TYPE)
        return {"status": "success", "count": loaded}
    except Exception as error:
        db.session.rollback()
        error_msg = str(error)
        logger.error('QCCompletedInvoiceRequestPending sync error: %s', error_msg)
        emit_sync_update('error', error_msg, 0, DATA_TYPE)
        return {"status": "error", "message": error_msg}
    finally:
        if conn:
            conn.close()


def sync_invoice_completed_pending_deliver_data_task():
    DATA_TYPE = 'invoice_completed_pending_deliver'
    start_time = time.monotonic()
    conn = None
    try:
        emit_sync_update('processing', 'Connecting to external database...', 10, DATA_TYPE)
        conn = get_external_db_connection()
        conn.set_session(readonly=True, autocommit=False)
        with conn.cursor() as settings_cursor:
            settings_cursor.execute("SET LOCAL statement_timeout = 0")
        query = """
        SELECT 
            make_owner, make, collection_owner, collection, order_branch, business_head_name, 
            party, po_date, po_number, order_type, order_request_type, 
            party, party_mobile_no, barcode_completion_date, barcoded_weight, 
            set_identifier, set_design_no, order_type, order_request_type, target_date, 
            net_weight, gross_weight, stone_weight, is_invoiced, 
            purchase_invoice_rate_requisition_number, invoice_ro, invoice_no, 
            invoice_date, invoice_amount, pending_to_deliver_pcs, pending_to_deliver_wt
        FROM ext_view.vw_invoice_completed_pending_to_deliver
        WHERE invoice_date IS NOT NULL AND CURRENT_DATE - DATE(invoice_date) >= 1
        """
        
        batch_size = 30_000
        loaded = 0
        logger.info('Invoice Completed Pending Deliver: opening source cursor with %s-row batches.', batch_size)
        with conn.cursor(name='invoice_completed_pending_deliver_sync') as cur:
            cur.execute(query)
            rows = cur.fetchmany(batch_size)
            logger.info('Invoice Completed Pending Deliver: fetched first %s rows in %.2f seconds.',
                        len(rows), time.monotonic() - start_time)
            if not rows:
                emit_sync_update('success', 'Successfully synced 0 records', 100, DATA_TYPE)
                return {"status": "success", "count": 0}

            db.session.execute(text("SET LOCAL lock_timeout = '15s'"))
            db.session.execute(text(
                f'LOCK TABLE "{InvoiceCompletedPendingDeliverSnapshot.__tablename__}" IN SHARE ROW EXCLUSIVE MODE'
            ))
            snapshot_date = datetime.now()
            db.session.query(InvoiceCompletedPendingDeliverSnapshot).delete(synchronize_session=False)
            while rows:
                records = [
                    dict(
                        snapshot_date=snapshot_date,
                        make_owner=row[0],
                        make=row[1],
                        collection_owner=row[2],
                        collection=row[3],
                        order_branch=row[4],
                        business_head_name=row[5],
                        party=row[6],
                        po_date=row[7],
                        po_number=row[8],
                        order_type=row[9],
                        order_request_type=row[10],
                        # party (repeat) is row[11]
                        party_mobile_no=row[12],
                        barcode_completion_date=row[13],
                        barcoded_weight=row[14],
                        set_identifier=row[15],
                        set_design_no=row[16],
                        # order_type (repeat) is row[17]
                        # order_request_type (repeat) is row[18]
                        target_date=row[19],
                        net_weight=row[20],
                        gross_weight=row[21],
                        stone_weight=row[22],
                        is_invoiced=bool(row[23]) if row[23] is not None else False,
                        purchase_invoice_rate_requisition_number=row[24],
                        invoice_ro=row[25],
                        invoice_no=row[26],
                        invoice_date=row[27],
                        invoice_amount=row[28],
                        pieces=row[29], # pending_to_deliver_pcs
                        weight=row[30]   # pending_to_deliver_wt
                    )
                    for row in rows
                ]
                db.session.bulk_insert_mappings(InvoiceCompletedPendingDeliverSnapshot, records)
                loaded += len(rows)
                logger.info('Invoice Completed Pending Deliver: loaded %s rows, awaiting commit.', loaded)
                emit_sync_update('processing', f'Loaded {loaded:,} Invoice Completed Pending Deliver records. Importing in batches...',
                                 60, DATA_TYPE)
                del records, rows
                rows = cur.fetchmany(batch_size)

        logger.info('Invoice Completed Pending Deliver: committing %s rows.', loaded)
        db.session.commit()
        logger.info('Synced %s Invoice Completed Pending Deliver rows in %.2f seconds.',
                    loaded, time.monotonic() - start_time)
        emit_sync_update('success', f'Successfully synced {loaded} records', 100, DATA_TYPE)
        return {"status": "success", "count": loaded}
    except Exception as error:
        db.session.rollback()
        error_msg = str(error)
        logger.error('InvoiceCompletedPendingDeliver sync error: %s', error_msg)
        emit_sync_update('error', error_msg, 0, DATA_TYPE)
        return {"status": "error", "message": error_msg}
    finally:
        if conn:
            conn.close()


def sync_branch_authority_data_task():
    DATA_TYPE = 'branch_authority'
    start_time = time.monotonic()
    conn = None
    try:
        emit_sync_update('processing', 'Connecting to external database...', 10, DATA_TYPE)
        conn = get_external_db_connection()
        conn.set_session(readonly=True, autocommit=False)
        with conn.cursor() as settings_cursor:
            settings_cursor.execute("SET LOCAL statement_timeout = 0")

        query = "SELECT branch_id, emp_code FROM ext_view.vw_branch_authority_data"
        batch_size = 30_000
        loaded = 0
        logger.info('Branch Authority: opening source cursor with %s-row batches.', batch_size)
        with conn.cursor(name='branch_authority_sync', cursor_factory=RealDictCursor) as cur:
            cur.execute(query)
            rows = cur.fetchmany(batch_size)
            logger.info('Branch Authority: fetched first %s rows in %.2f seconds.',
                        len(rows), time.monotonic() - start_time)
            if not rows:
                emit_sync_update('success', 'Successfully synced 0 records', 100, DATA_TYPE)
                return {"status": "success", "count": 0}

            db.session.execute(text("SET LOCAL lock_timeout = '15s'"))
            db.session.execute(text(
                f'LOCK TABLE "{BranchAuthoritySnapshot.__tablename__}" IN SHARE ROW EXCLUSIVE MODE'
            ))
            db.session.query(BranchAuthoritySnapshot).delete(synchronize_session=False)
            while rows:
                records = [
                    {'branch_id': row.get('branch_id'), 'emp_code': row.get('emp_code')}
                    for row in rows
                ]
                db.session.bulk_insert_mappings(BranchAuthoritySnapshot, records)
                loaded += len(rows)
                logger.info('Branch Authority: loaded %s rows, awaiting commit.', loaded)
                emit_sync_update('processing', f'Loaded {loaded:,} Branch Authority records. Importing in batches...',
                                 60, DATA_TYPE)
                del records, rows
                rows = cur.fetchmany(batch_size)

        logger.info('Branch Authority: committing %s rows.', loaded)
        db.session.commit()
        logger.info('Synced %s Branch Authority rows in %.2f seconds.',
                    loaded, time.monotonic() - start_time)
        emit_sync_update('success', f'Successfully synced {loaded} records', 100, DATA_TYPE)
        return {"status": "success", "count": loaded}
    except Exception as error:
        db.session.rollback()
        error_msg = str(error)
        logger.error('BranchAuthority sync error: %s', error_msg)
        emit_sync_update('error', error_msg, 0, DATA_TYPE)
        return {"status": "error", "message": error_msg}
    finally:
        if conn:
            conn.close()


def sync_qc_delay_management_data_task():
    DATA_TYPE = 'qc_delay_management'
    max_retries = 5
    retry_count = 0
    completed_stage = 0
    current_stage = 'Summary'
    snapshot_date = datetime.now()
    start_time = time.monotonic()

    while retry_count < max_retries:
        conn = None
        current_view = "initialization"
        try:
            emit_sync_update('processing', f'Connecting for {current_stage} (Attempt {retry_count + 1}/{max_retries})...', min(95, 5 + completed_stage * 25), DATA_TYPE)
            conn = get_external_db_connection()
            conn.set_session(readonly=True, autocommit=False)
            with conn.cursor() as settings_cursor:
                settings_cursor.execute("SET LOCAL statement_timeout = 0")
            batch_size = 30_000
            if completed_stage < 1:
                current_stage = 'Summary'
                db.session.execute(text("SET LOCAL lock_timeout = '15s'"))
                db.session.execute(text(f'LOCK TABLE "{QCDelayManagementSnapshot.__tablename__}" IN SHARE ROW EXCLUSIVE MODE'))
                # 1. Sync Summary Data
                emit_sync_update('processing', 'Fetching QC Summary data...', 10, DATA_TYPE)
                summary_query = """
                SELECT
                    qc_ro_id, qc_ro, qc_ro_code,
                    qc_issue_completed_receipt_pending_piece, qc_issue_completed_receipt_pending_weight,
                    delayed_qc_issue_completed_receipt_pending_piece, delayed_qc_issue_completed_receipt_pending_weight,
                    qc_receipt_completed_qc_pending_piece, qc_receipt_completed_qc_pending_weight,
                    delayed_qc_receipt_completed_qc_pending_piece, delayed_qc_receipt_completed_qc_pending_weight,
                    qc_completed_invoice_request_pending_piece, qc_completed_invoice_request_pending_weight,
                    delayed_qc_completed_invoice_request_pending_piece, delayed_qc_completed_invoice_request_pending_weight,
                    qc_ro_incharge, qc_ro_incharge_email, qc_ro_incharge_phone_number, qc_ro_address,
                    make, make_owner, make_owner_emp_code, order_id, party_code, party,
                    qc_issue_completed_date, qc_receipt_completed_date, qc_completed_date
                FROM ext_view.vw_qc_summary_data
                """
                current_view = "ext_view.vw_qc_summary_data"
                loaded = 0
                logger.info('QC Delay Management: reading %s in %s-row batches.', current_view, batch_size)
                with conn.cursor(name='qc_delay_management_summary_sync') as cur:
                    cur.execute(summary_query)
                    rows = cur.fetchmany(batch_size)
                    db.session.query(QCDelayManagementSnapshot).delete(synchronize_session=False)
                    while rows:
                        records = [
                            dict(
                                snapshot_date=snapshot_date,
                                qc_ro_id=row[0],
                                qc_ro=row[1],
                                qc_ro_code=row[2],
                                qc_issue_completed_receipt_pending_piece=row[3],
                                qc_issue_completed_receipt_pending_weight=row[4],
                                delayed_qc_issue_completed_receipt_pending_piece=row[5],
                                delayed_qc_issue_completed_receipt_pending_weight=row[6],
                                qc_receipt_completed_qc_pending_piece=row[7],
                                qc_receipt_completed_qc_pending_weight=row[8],
                                delayed_qc_receipt_completed_qc_pending_piece=row[9],
                                delayed_qc_receipt_completed_qc_pending_weight=row[10],
                                qc_completed_invoice_request_pending_piece=row[11],
                                qc_completed_invoice_request_pending_weight=row[12],
                                delayed_qc_completed_invoice_request_pending_piece=row[13],
                                delayed_qc_completed_invoice_request_pending_weight=row[14],
                                qc_ro_incharge=row[15],
                                qc_ro_incharge_email=row[16],
                                qc_ro_incharge_phone_number=row[17],
                                qc_ro_address=row[18],
                                make=row[19],
                                make_owner=row[20],
                                make_owner_emp_code=row[21],
                                order_id=row[22],
                                party_code=row[23],
                                party=row[24],
                                qc_issue_completed_date=row[25],
                                qc_receipt_completed_date=row[26],
                                qc_completed_date=row[27]
                            )
                            for row in rows
                        ]
                        db.session.bulk_insert_mappings(QCDelayManagementSnapshot, records)
                        loaded += len(rows)
                        logger.info('QC Delay Management: %s loaded %s rows, awaiting commit.', current_view, loaded)
                        emit_sync_update('processing', f'Loaded {loaded:,} rows from {current_view}...',
                                         25, DATA_TYPE)
                        del records, rows
                        rows = cur.fetchmany(batch_size)
                emit_sync_update('processing', 'Summary loaded. Syncing Segment 1 details...', 30, DATA_TYPE)
                db.session.commit()
                completed_stage = 1
                retry_count = 0

            if completed_stage < 2:
                current_stage = 'Segment 1'
                db.session.execute(text("SET LOCAL lock_timeout = '15s'"))
                db.session.execute(text(f'LOCK TABLE "{SupplierQCIssueReceiptPendingSnapshot.__tablename__}" IN SHARE ROW EXCLUSIVE MODE'))
                # 2. Segment 1 Details (QC issue completed - KJ receipt pending)
                s1_query = """
                SELECT
                    make_owner, make_owner_emp_code, collection_owner, collection, order_branch, '' as business_head_name,
                    party, po_date, po_number, order_type, order_request_type,
                    party_mobile_no, barcode_completion_date, barcoded_weight,
                    set_identifier, set_design_no, target_date, hm_request_no,
                    hm_ro, hallmark_agent, hm_agent_email, hm_agent_pnone_no,
                    hm_completed_at, qc_issue_receipt_no, qc_issue_receipt_date,
                    qc_ro, qc_ro_incharge, net_weight, gross_weight, stone_weight,
                    qc_pending_to_receipt_pcs, qc_pending_to_receipt_wt, po_number as order_no, set_design_no as design_no
                FROM ext_view.vw_supplier_qc_issue_completed_receipt_pending
                WHERE CURRENT_DATE - DATE(qc_issue_receipt_date) > 1
                """
                current_view = "ext_view.vw_supplier_qc_issue_completed_receipt_pending"
                loaded = 0
                logger.info('QC Delay Management: reading %s in %s-row batches.', current_view, batch_size)
                with conn.cursor(name='qc_delay_management_s1_sync') as cur:
                    cur.execute(s1_query)
                    rows = cur.fetchmany(batch_size)
                    db.session.query(SupplierQCIssueReceiptPendingSnapshot).delete(synchronize_session=False)
                    while rows:
                        records = [
                            dict(
                                snapshot_date=snapshot_date,
                                make_owner=row[0],
                                make_owner_emp_code=row[1],
                                collection_owner=row[2],
                                collection=row[3],
                                order_branch=row[4],
                                business_head_name=row[5],
                                party=row[6],
                                po_date=row[7],
                                po_number=row[8],
                                order_type=row[9],
                                order_request_type=row[10],
                                party_mobile_no=row[11],
                                barcode_completion_date=row[12],
                                barcoded_weight=row[13],
                                set_identifier=row[14],
                                set_design_no=row[15],
                                target_date=row[16],
                                hm_request_no=row[17],
                                hm_ro=row[18],
                                hallmark_agent=row[19],
                                hm_agent_email=row[20],
                                hm_agent_pnone_no=row[21],
                                hm_completed_at=row[22],
                                qc_issue_receipt_no=row[23],
                                qc_issue_receipt_date=row[24],
                                qc_ro=row[25],
                                qc_ro_incharge=row[26],
                                net_weight=row[27],
                                gross_weight=row[28],
                                stone_weight=row[29],
                                pieces=row[30],
                                weight=row[31],
                                order_no=row[32],
                                design_no=row[33]
                            )
                            for row in rows
                        ]
                        db.session.bulk_insert_mappings(SupplierQCIssueReceiptPendingSnapshot, records)
                        loaded += len(rows)
                        logger.info('QC Delay Management: %s loaded %s rows, awaiting commit.', current_view, loaded)
                        emit_sync_update('processing', f'Loaded {loaded:,} rows from {current_view}...',
                                         50, DATA_TYPE)
                        del records, rows
                        rows = cur.fetchmany(batch_size)
                emit_sync_update('processing', 'Segment 1 details loaded. Syncing Segment 2...', 60, DATA_TYPE)
                db.session.commit()
                completed_stage = 2
                retry_count = 0

            if completed_stage < 3:
                current_stage = 'Segment 2'
                db.session.execute(text("SET LOCAL lock_timeout = '15s'"))
                db.session.execute(text(f'LOCK TABLE "{QCReceiptCompletedQCPendingSnapshot.__tablename__}" IN SHARE ROW EXCLUSIVE MODE'))
                # 3. Segment 2 Details (QC Receipt Completed - QC Pending)
                s2_query = """
                SELECT
                    order_id, order_no, qc_ro_id, qc_ro, qc_ro_incharge, qc_ro_incharge_email, qc_ro_incharge_phone_no,
                    make_owner, make_owner_emp_code, make, collection_owner, collection, party, party_mobile_no, po_date,
                    delivery_target_date, po_number, order_type, order_request_type, design_no,
                    set_identifier, set_design_no, order_ro, order_branch, business_head_name,
                    order_incharge_email, order_incharge_phone_no, barcoded_weight, barcode_completion_date,
                    hm_completed_date, qc_issue_challan_no, qc_issue_challan_date, receipt_no, receipt_date,
                    net_weight, gross_weight, stone_weight
                FROM ext_view.vw_qc_receipt_completed_qc_pending
                """
                current_view = "ext_view.vw_qc_receipt_completed_qc_pending"
                loaded = 0
                logger.info('QC Delay Management: reading %s in %s-row batches.', current_view, batch_size)
                with conn.cursor(name='qc_delay_management_s2_sync') as cur:
                    cur.execute(s2_query)
                    rows = cur.fetchmany(batch_size)
                    db.session.query(QCReceiptCompletedQCPendingSnapshot).delete(synchronize_session=False)
                    while rows:
                        records = [
                            dict(
                                snapshot_date=snapshot_date,
                                order_id=row[0],
                                order_no=row[1],
                                qc_ro_id=row[2],
                                qc_ro=row[3],
                                qc_ro_incharge=row[4],
                                qc_ro_incharge_email=row[5],
                                qc_ro_incharge_phone_no=row[6],
                                make_owner=row[7],
                                make_owner_emp_code=row[8],
                                make=row[9],
                                collection_owner=row[10],
                                collection=row[11],
                                party=row[12],
                                party_mobile_no=row[13],
                                po_date=row[14],
                                delivery_target_date=row[15],
                                po_number=row[16],
                                order_type=row[17],
                                order_request_type=row[18],
                                design_no=row[19],
                                set_identifier=row[20],
                                set_design_no=row[21],
                                order_ro=row[22],
                                order_branch=row[23],
                                business_head_name=row[24],
                                order_incharge_email=row[25],
                                order_incharge_phone_no=row[26],
                                barcoded_weight=row[27],
                                barcode_completion_date=row[28],
                                hm_completed_date=row[29],
                                qc_issue_challan_no=row[30],
                                qc_issue_challan_date=row[31],
                                receipt_no=row[32],
                                receipt_date=row[33],
                                net_weight=row[34],
                                gross_weight=row[35],
                                stone_weight=row[36],
                                weight=row[35],
                                piece=1
                            )
                            for row in rows
                        ]
                        db.session.bulk_insert_mappings(QCReceiptCompletedQCPendingSnapshot, records)
                        loaded += len(rows)
                        logger.info('QC Delay Management: %s loaded %s rows, awaiting commit.', current_view, loaded)
                        emit_sync_update('processing', f'Loaded {loaded:,} rows from {current_view}...',
                                         75, DATA_TYPE)
                        del records, rows
                        rows = cur.fetchmany(batch_size)
                emit_sync_update('processing', 'Segment 2 details loaded. Syncing Segment 3...', 80, DATA_TYPE)
                db.session.commit()
                completed_stage = 3
                retry_count = 0

            if completed_stage < 4:
                current_stage = 'Segment 3'
                db.session.execute(text("SET LOCAL lock_timeout = '15s'"))
                db.session.execute(text(f'LOCK TABLE "{QCCompletedInvoiceRequestPendingSnapshot.__tablename__}" IN SHARE ROW EXCLUSIVE MODE'))
                # 4. Segment 3 Details (QC Completed - Invoice Request Pending)
                s3_query = """
                SELECT
                    order_id, order_no, qc_ro_id, qc_ro, qc_ro_incharge, qc_ro_incharge_email,
                    qc_ro_incharge_phone_no, make_owner, make_owner_emp_code, make, collection_owner, collection,
                    party, party_mobile_no, po_date, delivery_target_date, po_number,
                    order_type, order_request_type, design_no, set_identifier, set_design_no,
                    order_ro, order_branch, business_head_name, order_incharge_email,
                    order_incharge_phone_no, barcoded_weight, barcode_completion_date,
                    hm_completed_date, final_qc_receipt_no, final_qc_receipt_date,
                    qc_number, qc_completed_date, net_weight, gross_weight, stone_weight
                FROM ext_view.vw_qc_completed_invoice_request_pending
                """
                current_view = "ext_view.vw_qc_completed_invoice_request_pending"
                loaded = 0
                logger.info('QC Delay Management: reading %s in %s-row batches.', current_view, batch_size)
                with conn.cursor(name='qc_delay_management_s3_sync') as cur:
                    cur.execute(s3_query)
                    rows = cur.fetchmany(batch_size)
                    db.session.query(QCCompletedInvoiceRequestPendingSnapshot).delete(synchronize_session=False)
                    while rows:
                        records = [
                            dict(
                                snapshot_date=snapshot_date,
                                order_id=row[0],
                                order_no=row[1],
                                qc_ro_id=row[2],
                                qc_ro=row[3],
                                qc_ro_incharge=row[4],
                                qc_ro_incharge_email=row[5],
                                qc_ro_incharge_phone_no=row[6],
                                make_owner=row[7],
                                make_owner_emp_code=row[8],
                                make=row[9],
                                collection_owner=row[10],
                                collection=row[11],
                                party=row[12],
                                party_mobile_no=row[13],
                                po_date=row[14],
                                delivery_target_date=row[15],
                                po_number=row[16],
                                order_type=row[17],
                                order_request_type=row[18],
                                design_no=row[19],
                                set_identifier=row[20],
                                set_design_no=row[21],
                                order_ro=row[22],
                                order_branch=row[23],
                                business_head_name=row[24],
                                order_incharge_email=row[25],
                                order_incharge_phone_no=row[26],
                                barcoded_weight=row[27],
                                barcode_completion_date=row[28],
                                hm_completed_date=row[29],
                                final_qc_receipt_no=row[30],
                                final_qc_receipt_date=row[31],
                                qc_number=row[32],
                                qc_completed_date=row[33],
                                net_weight=row[34],
                                gross_weight=row[35],
                                stone_weight=row[36]
                            )
                            for row in rows
                        ]
                        db.session.bulk_insert_mappings(QCCompletedInvoiceRequestPendingSnapshot, records)
                        loaded += len(rows)
                        logger.info('QC Delay Management: %s loaded %s rows, awaiting commit.', current_view, loaded)
                        emit_sync_update('processing', f'Loaded {loaded:,} rows from {current_view}...',
                                         95, DATA_TYPE)
                        del records, rows
                        rows = cur.fetchmany(batch_size)
                db.session.commit()
                completed_stage = 4
                retry_count = 0

            logger.info('QC Delay Management: all four stages committed.')
            duration = time.monotonic() - start_time
            emit_sync_update('success', f"Successfully synced QC Delay Management data in {duration:.2f}s", 100, DATA_TYPE)
            return {"status": "success", "duration": duration}

        except Exception as e:
            db.session.rollback()
            retry_count += 1
            error_msg = f"QC Delay Management {current_stage} failed (Attempt {retry_count}/{max_retries}): {str(e)}"
            logger.error(error_msg)

            if retry_count >= max_retries:
                emit_sync_update('error', error_msg, 0, DATA_TYPE)
                return {"status": "error", "message": error_msg}

            emit_sync_update('processing', f"{current_stage} failed; retrying this stage in 5s... ({retry_count}/{max_retries}). Completed stages will not restart.", min(95, 10 + completed_stage * 25), DATA_TYPE)
            time.sleep(5)
        finally:
            if conn: conn.close()
def sync_qc_receipt_completed_pending_data_task():
    DATA_TYPE = 'qc_receipt_completed_pending'
    start_time = time.time()
    conn = None
    try:
        emit_sync_update('processing', 'Connecting to external database...', 10, DATA_TYPE)
        conn = get_external_db_connection()
    except Exception as e:
        error_msg = f"Connection failed: {str(e)}"
        logger.error(f"QCReceiptCompletedQCPending sync error: {error_msg}")
        emit_sync_update('error', f'Sync failed: {error_msg}', 0, DATA_TYPE)
        return {"status": "error", "message": error_msg}

    try:
        cur = conn.cursor()
        query = """
        SELECT 
            order_id, order_no, qc_ro_id, qc_ro, qc_ro_incharge, qc_ro_incharge_email, qc_ro_incharge_phone_no,
            make_owner, make, collection_owner, collection, party, party_mobile_no, po_date,
            delivery_target_date, po_number, order_type, order_request_type, design_no,
            set_identifier, set_design_no, order_ro, order_branch, business_head_name,
            order_incharge_email, order_incharge_phone_no, barcoded_weight, barcode_completion_date,
            hm_completed_date, qc_issue_challan_no, qc_issue_challan_date, receipt_no, receipt_date,
            net_weight, gross_weight, stone_weight
        FROM ext_view.vw_qc_receipt_completed_qc_pending
        """
        
        cur.execute("SET statement_timeout = 0")
        cur.execute(query)
        rows = cur.fetchall()
        logger.info(f"Fetched {len(rows)} rows from external DB in {time.time() - start_time:.2f}s")
        emit_sync_update('processing', f'Processing {len(rows)} records...', 40, DATA_TYPE)

        if rows:
            db.session.execute(text("TRUNCATE TABLE qc_receipt_completed_qc_pending_snapshots"))
            db.session.commit()

            snapshot_date = datetime.now()
            batch_size = 1000
            for i in range(0, len(rows), batch_size):
                batch = rows[i:i + batch_size]
                objects = [
                    QCReceiptCompletedQCPendingSnapshot(
                        snapshot_date=snapshot_date,
                        order_id=row[0],
                        order_no=row[1],
                        qc_ro_id=row[2],
                        qc_ro=row[3],
                        qc_ro_incharge=row[4],
                        qc_ro_incharge_email=row[5],
                        qc_ro_incharge_phone_no=row[6],
                        make_owner=row[7],
                        make=row[8],
                        collection_owner=row[9],
                        collection=row[10],
                        party=row[11],
                        party_mobile_no=row[12],
                        po_date=row[13],
                        delivery_target_date=row[14],
                        po_number=row[15],
                        order_type=row[16],
                        order_request_type=row[17],
                        design_no=row[18],
                        set_identifier=row[19],
                        set_design_no=row[20],
                        order_ro=row[21],
                        order_branch=row[22],
                        business_head_name=row[23],
                        order_incharge_email=row[24],
                        order_incharge_phone_no=row[25],
                        barcoded_weight=row[26],
                        barcode_completion_date=row[27],
                        hm_completed_date=row[28],
                        qc_issue_challan_no=row[29],
                        qc_issue_challan_date=row[30],
                        receipt_no=row[31],
                        receipt_date=row[32],
                        net_weight=row[33],
                        gross_weight=row[34],
                        stone_weight=row[35],
                        weight=row[34], # Standard weight field (using gross_weight)
                        piece=1         # Standard piece field (default to 1 per row for this view)
                    )
                    for row in batch
                ]
                db.session.bulk_save_objects(objects)
                db.session.commit()
                
                progress = 40 + int(((i + len(batch)) / len(rows)) * 50)
                emit_sync_update('processing', f'Saving batch {i//batch_size + 1}...', progress, DATA_TYPE)

        duration = time.time() - start_time
        emit_sync_update('success', f"Successfully synced {len(rows)} records", 100, DATA_TYPE)
        return {"status": "success", "count": len(rows)}

    except Exception as e:
        db.session.rollback()
        logger.error(f"Sync failed: {str(e)}")
        emit_sync_update('error', str(e), 0, DATA_TYPE)
        return {"status": "error", "message": str(e)}
    finally:
        if conn: conn.close()

def sync_hm_delay_management_data_task():
    DATA_TYPE = 'hm_delay_management'
    max_retries = 5
    retry_count = 0
    completed_stage = 0
    current_stage = 'Summary'
    snapshot_date = datetime.now()
    start_time = time.time()

    while retry_count < max_retries:
        conn = None
        try:
            emit_sync_update('processing', f'Connecting for {current_stage} (Attempt {retry_count + 1}/{max_retries})...', min(95, 5 + completed_stage * 25), DATA_TYPE)
            conn = get_external_db_connection()
            cur = conn.cursor()

            if completed_stage < 1:
                current_stage = 'Summary'
                # 1. Sync Summary Data
                emit_sync_update('processing', 'Fetching HM Summary data...', 10, DATA_TYPE)
                summary_query = """
                SELECT
                    hallmarking_center_id, hallmarking_center, hallmarking_center_code,
                    hm_issue_completed_receipt_pending_piece, hm_issue_completed_receipt_pending_weight,
                    hm_receipt_completed_hm_pending_piece, hm_receipt_completed_hm_pending_weight,
                    hm_completed_return_pending_piece, hm_completed_return_pending_weight
                FROM ext_view.vw_hm_summary_data
                """
                cur.execute(summary_query)
                summary_rows = cur.fetchall()

                db.session.execute(text("TRUNCATE TABLE hm_delay_management_snapshots"))
                summary_objects = [
                    HallmarkingDelayManagementSnapshot(
                        snapshot_date=snapshot_date,
                        hallmarking_center_id=row[0],
                        hallmarking_center=row[1],
                        hallmarking_center_code=row[2],
                        hm_issue_completed_receipt_pending_piece=row[3],
                        hm_issue_completed_receipt_pending_weight=row[4],
                        hm_receipt_completed_hm_pending_piece=row[5],
                        hm_receipt_completed_hm_pending_weight=row[6],
                        hm_completed_return_pending_piece=row[7],
                        hm_completed_return_pending_weight=row[8]
                    ) for row in summary_rows
                ]
                db.session.bulk_save_objects(summary_objects)
                db.session.commit()
                emit_sync_update('processing', 'Summary synced. Syncing Segment 1 details...', 30, DATA_TYPE)
                completed_stage = 1
                retry_count = 0

            if completed_stage < 2:
                current_stage = 'Segment 1'
                # 2. Segment 1 Details
                s1_query = """
                SELECT
                    orderid, make_owner, collection_owner, collection, order_ro,
                    order_branch, party, party_mobile_no, po_date, target_date,
                    po_number, order_type, order_request_type, order_no, required_weight,
                    design_no, set_identifier, set_design_no, barcode, is_barcoded,
                    is_supplier_hm_issue_challan_created, is_supplier_hm_issue_completed,
                    is_hm_agent_received, barcoded_weight, barcode_completion_date,
                    order_status, current_stage, hm_req_id, hm_issue_receipt_no,
                    hm_issue_receipt_date, hallmark_agent, hm_ro, hm_agent_email,
                    hm_agent_pnone_no, net_weight, gross_weight, stone_weight,
                    business_head_name, hm_receipt_pending_pcs, hm_receipt_pending_wt
                FROM ext_view.vw_supplier_hm_issue_completed_hm_receipt_pending
                """
                cur.execute(s1_query)
                s1_rows = cur.fetchall()
                db.session.execute(text("TRUNCATE TABLE supplier_hm_issue_receipt_pending_snapshots"))
                s1_objects = [
                    SupplierHMIssueReceiptPendingSnapshot(
                        snapshot_date=snapshot_date,
                        orderid=row[0], make_owner=row[1], collection_owner=row[2], collection=row[3], order_ro=row[4],
                        order_branch=row[5], party=row[6], party_mobile_no=row[7], po_date=row[8], target_date=row[9],
                        po_number=row[10], order_type=row[11], order_request_type=row[12], order_no=row[13], required_weight=row[14],
                        design_no=row[15], set_identifier=row[16], set_design_no=row[17], barcode=row[18], is_barcoded=row[19],
                        is_supplier_hm_issue_challan_created=row[20], is_supplier_hm_issue_completed=row[21],
                        is_hm_agent_received=row[22], barcoded_weight=row[23], barcode_completion_date=row[24],
                        order_status=row[25], current_stage=row[26], hm_req_id=row[27], hm_issue_receipt_no=row[28],
                        hm_issue_receipt_date=row[29], hallmarking_center=row[30], hm_ro=row[31], hm_agent_email=row[32],
                        hm_agent_pnone_no=row[33], net_weight=row[34], gross_weight=row[35], stone_weight=row[36],
                        business_head_name=row[37], hm_receipt_pending_pcs=row[38], hm_receipt_pending_wt=row[39]
                    ) for row in s1_rows
                ]
                db.session.bulk_save_objects(s1_objects)
                db.session.commit()
                emit_sync_update('processing', 'Segment 1 details synced. Syncing Segment 2...', 60, DATA_TYPE)
                completed_stage = 2
                retry_count = 0

            if completed_stage < 3:
                current_stage = 'Segment 2'
                # 3. Segment 2 Details
                s2_query = """
                SELECT
                    order_id, order_no, hm_request_number, hm_request_date, hm_ro_id,
                    hm_ro, hm_ro_incharge, hm_ro_incharge_email, hm_ro_incharge_phone_no,
                    agent_name, hm_agent_phone_no, hm_agent_email, make_owner, make,
                    collection_owner, collection, party, party_mobile_no, po_date,
                    delivery_target_date, po_number, order_type, order_request_type,
                    design_no, set_identifier, set_design_no, order_ro, order_branch,
                    business_head_name, order_incharge_email, order_incharge_phone_no,
                    barcoded_weight, barcode_completion_date, supplier_issue_challan_no,
                    supplier_issue_challan_date, agent_received_receipt_no,
                    agent_received_receipt_date, net_weight, gross_weight, stone_weight
                FROM ext_view.vw_hm_receipt_completed_hm_pending
                """
                cur.execute(s2_query)
                s2_rows = cur.fetchall()
                db.session.execute(text("TRUNCATE TABLE hm_receipt_completed_hm_pending_snapshots"))
                s2_objects = [
                    HMReceiptCompletedHMPendingSnapshot(
                        snapshot_date=snapshot_date,
                        order_id=row[0], order_no=row[1], hm_request_number=row[2], hm_request_date=row[3], hm_ro_id=row[4],
                        hm_ro=row[5], hm_ro_incharge=row[6], hm_ro_incharge_email=row[7], hm_ro_incharge_phone_no=row[8],
                        hallmarking_center=row[9], hm_agent_phone_no=row[10], hm_agent_email=row[11], make_owner=row[12], make=row[13],
                        collection_owner=row[14], collection=row[15], party=row[16], party_mobile_no=row[17], po_date=row[18],
                        delivery_target_date=row[19], po_number=row[20], order_type=row[21], order_request_type=row[22],
                        design_no=row[23], set_identifier=row[24], set_design_no=row[25], order_ro=row[26], order_branch=row[27],
                        business_head_name=row[28], order_incharge_email=row[29], order_incharge_phone_no=row[30],
                        barcoded_weight=row[31], barcode_completion_date=row[32], supplier_issue_challan_no=row[33],
                        supplier_issue_challan_date=row[34], agent_received_receipt_no=row[35],
                        agent_received_receipt_date=row[36], net_weight=row[37], gross_weight=row[38], stone_weight=row[39]
                    ) for row in s2_rows
                ]
                db.session.bulk_save_objects(s2_objects)
                db.session.commit()
                emit_sync_update('processing', 'Segment 2 details synced. Syncing Segment 3...', 80, DATA_TYPE)
                completed_stage = 3
                retry_count = 0

            if completed_stage < 4:
                current_stage = 'Segment 3'
                # 4. Segment 3 Details
                s3_query = """
                SELECT
                    order_id, make_owner, collection_owner, collection, order_ro,
                    order_branch, party, party_mobile_no, po_date, target_date,
                    po_number, order_type, order_request_type, order_no, required_weight,
                    design_no, set_identifier, set_design_no, barcode, is_hm_agent_received,
                    is_hallmark_completed, barcoded_weight, barcode_completion_date,
                    order_status, current_stage, hallmar_req_id, hm_request_no,
                    hallmark_agent, hallmark_status, hm_agent_invoice_receipt_no,
                    hm_agent_invoice_receipt_date, hm_ro, hm_agent_email, hm_agent_pnone_no,
                    hm_completed_at, hallmark_info_id, net_weight, gross_weight,
                    stone_weight, vehicle_no, logistic_mobile_no, logistic_date,
                    by_hand_name, pending_to_hm_recipt_return_piece, pending_to_hm_recipt_return_wt
                FROM ext_view.vw_hm_completed_return_pending
                """
                cur.execute(s3_query)
                s3_rows = cur.fetchall()
                db.session.execute(text("TRUNCATE TABLE hm_completed_return_pending_snapshots"))
                s3_objects = [
                    HMCompletedReturnPendingSnapshot(
                        snapshot_date=snapshot_date,
                        order_id=row[0], make_owner=row[1], collection_owner=row[2], collection=row[3], order_ro=row[4],
                        order_branch=row[5], party=row[6], party_mobile_no=row[7], po_date=row[8], target_date=row[9],
                        po_number=row[10], order_type=row[11], order_request_type=row[12], order_no=row[13], required_weight=row[14],
                        design_no=row[15], set_identifier=row[16], set_design_no=row[17], barcode=row[18],
                        is_hm_agent_received=row[19], is_hallmark_completed=row[20],
                        barcoded_weight=row[21], barcode_completion_date=row[22],
                        order_status=row[23], current_stage=row[24], hallmar_req_id=row[25], hm_request_no=row[26],
                        hallmarking_center=row[27], hallmark_status=row[28], hm_agent_invoice_receipt_no=row[29],
                        hm_agent_invoice_receipt_date=row[30], hm_ro=row[31], hm_agent_email=row[32], hm_agent_pnone_no=row[33],
                        hm_completed_at=row[34], hallmark_info_id=row[35], net_weight=row[36], gross_weight=row[37],
                        stone_weight=row[38], vehicle_no=row[39], logistic_mobile_no=row[40], logistic_date=row[41],
                        by_hand_name=row[42], pending_to_hm_recipt_return_piece=row[43], pending_to_hm_recipt_return_wt=row[44]
                    ) for row in s3_rows
                ]
                db.session.bulk_save_objects(s3_objects)
                db.session.commit()
                completed_stage = 4
                retry_count = 0

            duration = time.time() - start_time
            emit_sync_update('success', f"Successfully synced HM Delay Management data in {duration:.2f}s", 100, DATA_TYPE)
            return {"status": "success", "duration": duration}

        except Exception as e:
            db.session.rollback()
            retry_count += 1
            error_msg = f"HM Delay Management {current_stage} failed (Attempt {retry_count}/{max_retries}): {str(e)}"
            logger.error(error_msg)

            if retry_count >= max_retries:
                emit_sync_update('error', error_msg, 0, DATA_TYPE)
                return {"status": "error", "message": error_msg}

            emit_sync_update('processing', f"{current_stage} failed; retrying this stage in 5s... ({retry_count}/{max_retries}). Completed stages will not restart.", min(95, 10 + completed_stage * 25), DATA_TYPE)
            time.sleep(5)
        finally:
            if conn: conn.close()
def sync_party_delay_management_data_task():
    DATA_TYPE = 'party_delay_management'
    max_retries = 5
    retry_count = 0
    completed_stage = 0
    current_stage = 'Summary'
    snapshot_date = datetime.now()
    start_time = time.time()

    while retry_count < max_retries:
        conn = None
        try:
            emit_sync_update('processing', f'Connecting for {current_stage} (Attempt {retry_count + 1}/{max_retries})...', min(95, 5 + completed_stage * 10), DATA_TYPE)
            conn = get_external_db_connection()
            cur = conn.cursor()

            if completed_stage < 1:
                current_stage = 'Summary'
                # 1. Sync Summary Data
                emit_sync_update('processing', 'Fetching Party Summary data...', 10, DATA_TYPE)
                summary_query = """
                SELECT party, party_code, make, make_owner, make_owner_emp_code, party_address,
                       invited_pending_orders, invited_pending_weight,
                       process_pending_orders, process_pending_weight,
                       process_completed_barcode_pending_orders, process_completed_barcode_pending_weight,
                       barcode_completed_bis_request_pending_orders, barcode_completed_bis_request_pending_weight,
                       bis_request_completed_hm_issue_pending_orders, bis_request_completed_hm_issue_pending_weight,
                       hm_receipt_return_completed_qc_issue_pending, hm_receipt_return_completed_qc_issue_pending_weight,
                       invoice_generated_invoice_approve_pending, invoice_generated_invoice_approve_pending_weight,
                       invoice_approved_not_synched_to_muziris, invoice_approved_not_synched_to_muziris_weight,
                       total_pieces, total_weight,
                       order_date, accepted_date, barcoded_completed_date, bis_request_complete_date,
                       hm_receipt_return_completed_date, invoice_generated_date, invoice_approved_date
                FROM ext_view.vw_party_summary
                """
                cur.execute(summary_query)
                summary_rows = cur.fetchall()

                db.session.execute(text("TRUNCATE TABLE party_delay_management_snapshots"))
                summary_objects = [
                    PartyDelayManagementSnapshot(
                        snapshot_date=snapshot_date,
                        party=row[0],
                        party_code=row[1],
                        make=row[2],
                        make_owner=row[3],
                        make_owner_emp_code=row[4],
                        party_address=row[5],
                        invited_pending_orders=row[6],
                        invited_pending_weight=row[7],
                        process_pending_orders=row[8],
                        process_pending_weight=row[9],
                        process_completed_barcode_pending_orders=row[10],
                        process_completed_barcode_pending_weight=row[11],
                        barcode_completed_bis_request_pending_orders=row[12],
                        barcode_completed_bis_request_pending_weight=row[13],
                        bis_request_completed_hm_issue_pending_orders=row[14],
                        bis_request_completed_hm_issue_pending_weight=row[15],
                        hm_receipt_return_completed_qc_issue_pending=row[16],
                        hm_receipt_return_completed_qc_issue_pending_weight=row[17],
                        invoice_generated_invoice_approve_pending=row[18],
                        invoice_generated_invoice_approve_pending_weight=row[19],
                        invoice_approved_not_synched_to_muziris=row[20],
                        invoice_approved_not_synched_to_muziris_weight=row[21],
                        total_pieces=row[22],
                        total_weight=row[23],
                        order_date=row[24],
                        accepted_date=row[25],
                        barcoded_completed_date=row[26],
                        bis_request_complete_date=row[27],
                        hm_receipt_return_completed_date=row[28],
                        invoice_generated_date=row[29],
                        invoice_approved_date=row[30]
                    ) for row in summary_rows
                ]
                db.session.bulk_save_objects(summary_objects)
                db.session.commit()
                emit_sync_update('processing', 'Summary synced. Syncing Segment 1 details...', 15, DATA_TYPE)
                completed_stage = 1
                retry_count = 0

            if completed_stage < 2:
                current_stage = 'Segment 1'
                # 2. Segment 1 Details (Accept Pending)
                s1_query = "SELECT make_owner, collection_owner, make_owner_emp_code, collection, order_branch, branch_id, po_date, po_number, party, party_mobile_no, set_identifier, set_design_no, order_type, order_request_type, target_date, business_head_name, business_head_phone_number, barcoded_weight, required_weight, order_status, stone_weight, net_weight, order_no FROM ext_view.vw_invited_order_details"
                try:
                    cur.execute(s1_query)
                    s1_rows = cur.fetchall()
                    db.session.execute(text("TRUNCATE TABLE party_accept_pending_snapshots"))
                    s1_objects = [PartyAcceptPendingSnapshot(snapshot_date=snapshot_date, **dict(zip([c.name for c in PartyAcceptPendingSnapshot.__table__.columns if c.name not in ['id', 'snapshot_date', 'updated_at']], row))) for row in s1_rows]
                    db.session.bulk_save_objects(s1_objects)
                    db.session.commit()
                except Exception as e:
                    raise Exception(f"Segment 1 (vw_invited_order_details) failed: {str(e)}")
                emit_sync_update('processing', 'Segment 1 synced. Syncing Segment 2...', 25, DATA_TYPE)
                completed_stage = 2
                retry_count = 0

            if completed_stage < 3:
                current_stage = 'Segment 2'
                # 3. Segment 2 Details (Process Pending)
                s2_query = "SELECT make_owner, collection_owner, make_owner_emp_code, collection, order_branch, branch_id, po_date, po_number, party, party_mobile_no, set_identifier, set_design_no, order_type, order_request_type, target_date, business_head_name, business_head_phone_number, barcoded_weight, required_weight, order_status, stone_weight, net_weight, order_no, accepted_date FROM ext_view.vw_process_pending_order_details"
                try:
                    cur.execute(s2_query)
                    s2_rows = cur.fetchall()
                    db.session.execute(text("TRUNCATE TABLE party_process_pending_snapshots"))
                    s2_objects = [PartyProcessPendingSnapshot(snapshot_date=snapshot_date, **dict(zip([c.name for c in PartyProcessPendingSnapshot.__table__.columns if c.name not in ['id', 'snapshot_date', 'updated_at']], row))) for row in s2_rows]
                    db.session.bulk_save_objects(s2_objects)
                    db.session.commit()
                except Exception as e:
                    raise Exception(f"Segment 2 (vw_process_pending_order_details) failed: {str(e)}")
                emit_sync_update('processing', 'Segment 2 synced. Syncing Segment 3...', 35, DATA_TYPE)
                completed_stage = 3
                retry_count = 0

            if completed_stage < 4:
                current_stage = 'Segment 3'
                # 4. Segment 3 Details (Barcode Pending)
                s3_query = "SELECT make_owner, collection_owner, make_owner_emp_code, collection, order_branch, branch_id, po_date, po_number, party, party_mobile_no, set_identifier, set_design_no, order_type, order_request_type, target_date, business_head_name, business_head_phone_number, barcoded_weight, required_weight, order_status, stone_weight, net_weight, order_no, accepted_date FROM ext_view.vw_barcode_pending_order_details"
                try:
                    cur.execute(s3_query)
                    s3_rows = cur.fetchall()
                    db.session.execute(text("TRUNCATE TABLE party_barcode_pending_snapshots"))
                    s3_objects = [PartyBarcodePendingSnapshot(snapshot_date=snapshot_date, **dict(zip([c.name for c in PartyBarcodePendingSnapshot.__table__.columns if c.name not in ['id', 'snapshot_date', 'updated_at']], row))) for row in s3_rows]
                    db.session.bulk_save_objects(s3_objects)
                    db.session.commit()
                except Exception as e:
                    raise Exception(f"Segment 3 (vw_barcode_pending_order_details) failed: {str(e)}")
                emit_sync_update('processing', 'Segment 3 synced. Syncing Segment 4...', 45, DATA_TYPE)
                completed_stage = 4
                retry_count = 0

            if completed_stage < 5:
                current_stage = 'Segment 4'
                # 5. Segment 4 Details (Barcode Completed - BIS Request Pending)
                s4_query = "SELECT make_owner, collection_owner, make_owner_emp_code, collection, order_branch, order_branch_id, po_date, po_number, order_pieces, order_wt, order_status, party, party_mobile_no, set_identifier, set_design_no, order_type, order_request_type, target_date, business_head_name, barcode_completion_date, pending_piece, pending_weight, delay_days FROM ext_view.vw_barcode_completed_bis_request_delay"
                try:
                    cur.execute(s4_query)
                    s4_rows = cur.fetchall()
                    db.session.execute(text("TRUNCATE TABLE party_barcode_completed_bis_request_pending_snapshots"))
                    s4_objects = [PartyBarcodeCompletedBISRequestPendingSnapshot(snapshot_date=snapshot_date, **dict(zip([c.name for c in PartyBarcodeCompletedBISRequestPendingSnapshot.__table__.columns if c.name not in ['id', 'snapshot_date', 'updated_at']], row))) for row in s4_rows]
                    db.session.bulk_save_objects(s4_objects)
                    db.session.commit()
                except Exception as e:
                    raise Exception(f"Segment 4 (vw_barcode_completed_bis_request_delay) failed: {str(e)}")
                emit_sync_update('processing', 'Segment 4 synced. Syncing Segment 5...', 55, DATA_TYPE)
                completed_stage = 5
                retry_count = 0

            if completed_stage < 6:
                current_stage = 'Segment 5'
                # 6. Segment 5 Details (BIS Request Completed - HM Issue Pending)
                s5_query = "SELECT make_owner, collection_owner, make_owner_emp_code, collection, order_branch, order_branch_id, po_date, po_number, order_pieces, order_wt, order_status, party, party_mobile_no, set_identifier, set_design_no, order_type, order_request_type, target_date, business_head_name, barcode_completion_date, pending_piece, pending_weight, delay_days FROM ext_view.vw_bis_request_completed_hm_issue_delay"
                try:
                    cur.execute(s5_query)
                    s5_rows = cur.fetchall()
                    db.session.execute(text("TRUNCATE TABLE party_bis_request_completed_hm_issue_pending_snapshots"))
                    s5_objects = [PartyBISRequestCompletedHMIssuePendingSnapshot(snapshot_date=snapshot_date, **dict(zip([c.name for c in PartyBISRequestCompletedHMIssuePendingSnapshot.__table__.columns if c.name not in ['id', 'snapshot_date', 'updated_at']], row))) for row in s5_rows]
                    db.session.bulk_save_objects(s5_objects)
                    db.session.commit()
                except Exception as e:
                    raise Exception(f"Segment 5 (vw_bis_request_completed_hm_issue_delay) failed: {str(e)}")
                emit_sync_update('processing', 'Segment 5 synced. Syncing Segment 6...', 65, DATA_TYPE)
                completed_stage = 6
                retry_count = 0

            if completed_stage < 7:
                current_stage = 'Segment 6'
                # 7. Segment 6 Details (HM Receipt Return Completed - QC Issue Pending)
                s6_query = "SELECT order_id, make_owner, collection_owner, make_owner_emp_code, collection, order_ro, order_branch, party, party_mobile_no, po_date, target_date, po_number, order_type, order_request_type, order_no, required_weight, design_no, set_identifier, set_design_no, barcode, is_hm_agent_received, barcoded_weight, barcode_completion_date, order_status, current_stage, hallmar_req_id, hm_request_no, hallmark_agent, hallmark_status, hm_ro, hm_agent_email, hm_agent_pnone_no, hm_completed_at, hallmark_info_id, net_weight, gross_weight, stone_weight, business_head_name, '+91' as business_head_phone_number, hm_agent_invoice_receipt_no, hm_agent_invoice_receipt_date, pending_to_final_qc_issue_pcs, pending_to_final_qc_issue_weight FROM ext_view.vw_hm_return_received_qc_issue_pending"
                try:
                    cur.execute(s6_query)
                    s6_rows = cur.fetchall()
                    db.session.execute(text("TRUNCATE TABLE party_qc_issue_pending_snapshots"))
                    s6_objects = [PartyHMReceiptCompletedQCIssuePendingSnapshot(snapshot_date=snapshot_date, **dict(zip([c.name for c in PartyHMReceiptCompletedQCIssuePendingSnapshot.__table__.columns if c.name not in ['id', 'snapshot_date', 'updated_at']], row))) for row in s6_rows]
                    db.session.bulk_save_objects(s6_objects)
                    db.session.commit()
                except Exception as e:
                    raise Exception(f"Segment 6 (vw_hm_return_received_qc_issue_pending) failed: {str(e)}")
                emit_sync_update('processing', 'Segment 6 synced. Syncing Segment 7...', 75, DATA_TYPE)
                completed_stage = 7
                retry_count = 0

            if completed_stage < 8:
                current_stage = 'Segment 7'
                # 8. Segment 7 Details (Invoice Generated - Invoice Approve Pending)
                s7_query = "SELECT make_owner, collection_owner, make_owner_emp_code, collection, order_branch, order_branch_id, po_date, po_number, order_pieces, order_wt, order_status, party, party_mobile_no, set_identifier, set_design_no, order_type, order_request_type, target_date, business_head_name, invoice_no, invoice_generated_date, pending_piece, pending_weight, delay_days FROM ext_view.vw_invoice_generated_invoice_approve_delay"
                try:
                    cur.execute(s7_query)
                    s7_rows = cur.fetchall()
                    db.session.execute(text("TRUNCATE TABLE party_invoice_generated_invoice_approve_pending_snapshots"))
                    s7_objects = [PartyInvoiceGeneratedInvoiceApprovePendingSnapshot(snapshot_date=snapshot_date, **dict(zip([c.name for c in PartyInvoiceGeneratedInvoiceApprovePendingSnapshot.__table__.columns if c.name not in ['id', 'snapshot_date', 'updated_at']], row))) for row in s7_rows]
                    db.session.bulk_save_objects(s7_objects)
                    db.session.commit()
                except Exception as e:
                    raise Exception(f"Segment 7 (vw_invoice_generated_invoice_approve_delay) failed: {str(e)}")
                emit_sync_update('processing', 'Segment 7 synced. Syncing Segment 8...', 85, DATA_TYPE)
                completed_stage = 8
                retry_count = 0

            if completed_stage < 9:
                current_stage = 'Segment 8'
                # 9. Segment 8 Details (Invoice Approved - Not Synched to Muziris)
                s8_query = "SELECT make_owner, collection_owner, make_owner_emp_code, collection, order_branch, order_branch_id, po_date, po_number, order_pieces, order_wt, order_status, party, party_mobile_no, set_identifier, set_design_no, order_type, order_request_type, target_date, business_head_name, invoice_no, invoice_approved_date, pending_piece, pending_weight, delay_days FROM ext_view.vw_invoice_approved_not_synched_delay"
                try:
                    cur.execute(s8_query)
                    s8_rows = cur.fetchall()
                    db.session.execute(text("TRUNCATE TABLE party_invoice_approved_not_synched_to_muziris_snapshots"))
                    s8_objects = [PartyInvoiceApprovedNotSynchedToMuzirisSnapshot(snapshot_date=snapshot_date, **dict(zip([c.name for c in PartyInvoiceApprovedNotSynchedToMuzirisSnapshot.__table__.columns if c.name not in ['id', 'snapshot_date', 'updated_at']], row))) for row in s8_rows]
                    db.session.bulk_save_objects(s8_objects)
                    db.session.commit()
                except Exception as e:
                    raise Exception(f"Segment 8 (vw_invoice_approved_not_synched_delay) failed: {str(e)}")
                completed_stage = 9
                retry_count = 0

            duration = time.time() - start_time
            emit_sync_update('success', f"Successfully synced Vendor Delay Management data in {duration:.2f}s", 100, DATA_TYPE)
            return {"status": "success", "duration": duration}

        except Exception as e:
            db.session.rollback()
            retry_count += 1
            error_msg = f"Vendor Delay Management {current_stage} failed (Attempt {retry_count}/{max_retries}): {str(e)}"
            logger.error(error_msg)

            if retry_count >= max_retries:
                emit_sync_update('error', error_msg, 0, DATA_TYPE)
                return {"status": "error", "message": error_msg}

            emit_sync_update('processing', f"{current_stage} failed; retrying this stage in 5s... ({retry_count}/{max_retries}). Completed stages will not restart.", min(95, 10 + completed_stage * 10), DATA_TYPE)
            time.sleep(5)
        finally:
            if conn: conn.close()


def sync_order_fulfillment_aging_matrix_task(task_type_override=None, progress_range=(0, 100), is_subtask=False) -> Dict[str, Any]:
    conn = None
    TASK_TYPE = task_type_override or 'order_fulfillment_aging_matrix'
    
    def emit(status, message, progress):
        emit_combined_sync_update(status, message, progress, TASK_TYPE, progress_range, is_subtask)

    try:
        emit('processing', 'Starting Order Fulfillment Value Aging Matrix Sync...', 5)
        conn = get_kjch_db_connection()
        cur = conn.cursor(cursor_factory=RealDictCursor)
        
        emit('processing', 'Fetching data from Muziris.DmdInvoiceSummary_KJCH...', 20)
        query = """
            SELECT *,
                   regexp_replace(purity::text, '\\.0+$|(\\.[0-9]*[1-9])0+$', '\\1') AS normalized_purity
            FROM Muziris."DmdInvoiceDateWiseSummary"
        """
        
        start_time = time.time()
        cur.execute("SET statement_timeout = 0")
        cur.execute(query)
        rows = cur.fetchall()
        duration = time.time() - start_time
        
        logger.info(f"OrderFulfillmentValueAgingMatrix query took {duration:.2f} seconds.")
        emit('processing', f'Fetched {len(rows)} records in {int(duration)}s. Processing and updating local database...', 50)
        
        # Clear existing
        db.session.query(OrderFulfillmentValueAgingMatrixSnapshot).delete()
        
        # Helper to format bucket label
        from datetime import timedelta, date
        def get_bucket_label(dt):
            if not dt:
                return ""
            month_str = dt.strftime("%b") # e.g. "Jan"
            day = dt.day
            if day <= 15:
                return f"{month_str} 1 to 15"
            else:
                if dt.month == 12:
                    last_day = 31
                else:
                    last_day = (date(dt.year, dt.month + 1, 1) - timedelta(days=1)).day
                return f"{month_str} 16 to {last_day}"

        # Insert new using high-performance bulk mappings
        new_records = []
        updated_at = datetime.utcnow()
        for row in rows:
            inv_date = row.get('invoicedate')
            if isinstance(inv_date, str):
                try:
                    inv_date = datetime.strptime(inv_date, "%Y-%m-%d").date()
                except:
                    inv_date = None
            elif isinstance(inv_date, datetime):
                inv_date = inv_date.date()
            
            inv_date_range = row.get('inv_date_range')
            order_date_range = row.get('order_date_range')
            
            inv_netvalue = float(row.get('inv_netvalue') or 0.0)
            ordervalue = float(row.get('ordervalue') or 0.0)
            
            new_records.append({
                'invoiceno': row.get('invoiceno'),
                'invoicedate': inv_date,
                'purchaseoffice': row.get('purchaseoffice') or 'Unknown',
                'suppliername': row.get('suppliername') or 'Unknown',
                'groupname': row.get('groupname') or 'Unknown',
                'sectionname': row.get('sectionname') or 'Unknown',
                'purity': row.get('normalized_purity') or 'Unknown',
                'invoicegrwt': float(row.get('invoicegrwt') or 0.0),
                'diamondcarat': float(row.get('diamondcarat') or 0.0),
                'colourstonecarat': float(row.get('colourstonecarat') or 0.0),
                'netweight': float(row.get('netweight') or 0.0),
                'inv_netvalue': inv_netvalue,
                'orderno': row.get('orderno') or row.get('invoiceno') or 'Unknown',
                'inv_date_range': inv_date_range,
                'order_date_range': order_date_range,
                'ordervalue': ordervalue,
                'locationtype': row.get('locationtype') or 'Unknown',
                'locationid': row.get('locationid') or 'Unknown',
                'locationname': row.get('locationname') or 'Unknown',
                'locationstatus': row.get('locationstatus') or 'Unknown',
                'snapshot_date': date.today(),
                'updated_at': updated_at
            })
        
        db.session.bulk_insert_mappings(OrderFulfillmentValueAgingMatrixSnapshot, new_records)
        db.session.commit()
        
        try:
            clear_report_cache(redis_client)
            cache_msg = " Cache cleared."
        except Exception as ce:
            logger.error(f"Failed to clear cache during Order Fulfillment sync: {ce}")
            cache_msg = " Cache clear failed."
        
        emit('success', f'Sync completed! {len(rows)} records updated.{cache_msg}', 100)
        return {"status": "success", "count": len(rows)}
    except Exception as e:
        db.session.rollback()
        error_msg = str(e)
        logger.error(f"OrderFulfillmentValueAgingMatrix Sync error: {error_msg}")
        emit('error', f'Sync failed: {error_msg}', 0)
        return {"status": "error", "message": error_msg}
    finally:
        if conn: conn.close()


def sync_collection_wise_average_delivery_days_task(task_type_override=None, progress_range=(0, 100), is_subtask=False) -> Dict[str, Any]:
    TASK_TYPE = task_type_override or 'collection_wise_average_delivery_days'

    def emit(status, message, progress):
        emit_combined_sync_update(status, message, progress, TASK_TYPE, progress_range, is_subtask)

    source_view = 'ext_view.vw_muziris_inshop_receipt_tracking'
    batch_size = 2000

    def fetch_page(query, params, checkpoint):
        max_attempts = 3
        for attempt in range(1, max_attempts + 1):
            conn = None
            try:
                conn = get_external_db_connection()
                conn.set_session(readonly=True, autocommit=False)
                with conn.cursor() as settings_cursor:
                    settings_cursor.execute("SET LOCAL statement_timeout = '3min'")
                with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                    cursor.execute(query, params)
                    return cursor.fetchall()
            except (psycopg2.OperationalError, psycopg2.InterfaceError) as exc:
                logger.warning('Collection delivery sync: %s failed (attempt %s/%s): %s',
                               checkpoint, attempt, max_attempts, exc)
                if attempt == max_attempts:
                    raise
                emit('processing', f'Connection lost while reading {checkpoint}. Retrying in 5 seconds...', 50)
            finally:
                if conn is not None:
                    conn.close()
            time.sleep(5)

    try:
        emit('processing', 'Starting Collection Wise Average Delivery Days Sync...', 5)
        start_time = time.monotonic()
        stats, = fetch_page(f'SELECT COUNT(*) AS row_count, COUNT(id) AS id_count, MAX(id) AS max_id '
                            f'FROM {source_view}', (), 'source row count')
        expected_count = stats['row_count']
        if expected_count != stats['id_count']:
            raise ValueError('The delivery days source contains rows with missing IDs.')

        db.session.execute(text("SET LOCAL lock_timeout = '15s'"))
        db.session.execute(text("SET LOCAL statement_timeout = '3min'"))
        db.session.execute(text(
            'LOCK TABLE snapshot_collection_wise_average_delivery_days IN SHARE ROW EXCLUSIVE MODE'
        ))
        db.session.query(CollectionWiseAverageDeliveryDaysSnapshot).delete(synchronize_session=False)
        emit('processing', 'Updating the local delivery days snapshot in batches...', 50)
        next_progress_log = time.monotonic() + 30
        last_id = None
        loaded = 0

        while expected_count and last_id != stats['max_id']:
            filters = 'id <= %s'
            params = [stats['max_id']]
            if last_id is not None:
                filters += ' AND id > %s'
                params.append(last_id)
            rows = fetch_page(f'SELECT * FROM {source_view} WHERE {filters} ORDER BY id LIMIT %s',
                              (*params, batch_size), f'rows after ID {last_id}' if last_id is not None else 'first batch')
            if not rows:
                break

            new_records = []
            for row in rows:
                new_records.append({
                    'id': row.get('id'),
                    'order_id': row.get('order_id'),
                    'purchase_bill_id': row.get('purchase_bill_id'),
                    'morr_id': row.get('morr_id'),
                    'item_definition_id': row.get('item_definition_id'),
                    'branch_id': row.get('branch_id'),
                    'location': row.get('location'),
                    'state': row.get('state'),
                    'location_ro': row.get('location_ro'),
                    'group_id': row.get('group_id'),
                    'group_name': row.get('group'),
                    'purity_id': row.get('purity_id'),
                    'purity': row.get('purity'),
                    'classification_id': row.get('classification_id'),
                    'classification': row.get('classification'),
                    'sub_classification_id': row.get('sub_classification_id'),
                    'sub_classification': row.get('sub_classification'),
                    'section_id': row.get('section_id'),
                    'section': row.get('section'),
                    'type_id': row.get('type_id'),
                    'type': row.get('type'),
                    'make_id': row.get('make_id'),
                    'make': row.get('make'),
                    'master_collection_id': row.get('master_collection_id'),
                    'master_collection': row.get('master_collection'),
                    'collection_id': row.get('collection_id'),
                    'collection': row.get('collection'),
                    'sub_section_id': row.get('sub_section_id'),
                    'sub_section': row.get('sub_section'),
                    'gender_id': row.get('gender_id'),
                    'gender': row.get('gender'),
                    'wide_range_id': row.get('wide_range_id'),
                    'wide_range': row.get('wide_range'),
                    'weight': row.get('weight'),
                    'size_id': row.get('size_id'),
                    'size': row.get('size'),
                    'screw_type_id': row.get('screw_type_id'),
                    'screw_type': row.get('screw_type'),
                    'design_id': row.get('design_id'),
                    'design_no': row.get('design_no'),
                    'barcode_no': row.get('barcode_no'),
                    'ordered_date': row.get('ordered_date'),
                    'crystal_invoice_date': row.get('crystal_invoice_date'),
                    'muziris_inshop_received_date': row.get('muziris_inshop_received_date'),
                    'morr_received_date': row.get('morr_received_date'),
                    'is_excluded': row.get('is_excluded'),
                    'received_branch_id': row.get('received_branch_id'),
                    'received_location': row.get('received_location'),
                    'last_updated_at': row.get('last_updated_at'),
                    'order_request_type': row.get('order_request_type'),
                    'order_request_type_name': row.get('order_request_type_name'),
                    'current_branch_id': row.get('current_branch_id'),
                    'current_location': row.get('current_location'),
                    'hm_issue_date': row.get('hm_issue_date'),
                    'qc_issue_date': row.get('qc_issue_date'),
                    'hm_receipt_date': row.get('hm_receipt_date'),
                    'qc_receipt_date': row.get('qc_receipt_date'),
                    'branch_type': row.get('branch_type'),
                    'by_hand': row.get('by_hand'),
                    'supplier_id': row.get('supplier_id'),
                    'supplier_name': row.get('supplier_name'),
                    'delivery_days': row.get('delivery_days'),
                    'order_period': row.get('order_period'),
                    'classification_owner': row.get('classification_owner'),
                    'make_owner': row.get('make_owner'),
                    'collection_owner': row.get('collection_owner'),
                    'classification_user_code': row.get('classification_user_code'),
                    'make_user_code': row.get('make_user_code'),
                    'collection_user_code': row.get('collection_user_code'),
                    'is_re_ordered': row.get('is_re_ordered'),
                    'in_transit_days': row.get('in_transit_days')
                })

            db.session.bulk_insert_mappings(CollectionWiseAverageDeliveryDaysSnapshot, new_records)
            loaded += len(rows)

            last_id = rows[-1]['id']
            now = time.monotonic()
            if now >= next_progress_log:
                logger.info('Collection Wise Average Delivery Days: loaded %s/%s rows through ID %s.',
                            loaded, expected_count, last_id)
                emit('processing', f'Loaded {loaded:,} / {expected_count:,} delivery days records...', 70)
                next_progress_log = now + 30

        if loaded != expected_count:
            raise ValueError(f'Expected {expected_count:,} source rows but loaded {loaded:,}. '
                             'The source IDs may be duplicated or the source changed during sync.')

        db.session.commit()
        logger.info('Synced %s Collection Wise Average Delivery Days rows in %.2f seconds.',
                    loaded, time.monotonic() - start_time)
        emit('success', f'Sync completed! {loaded:,} records updated.', 100)
        return {"status": "success", "count": loaded}
    except Exception as exc:
        db.session.rollback()
        error_msg = str(exc)
        logger.error('CollectionWiseAverageDeliveryDays sync failed: %s', error_msg)
        emit('error', f'Sync failed: {error_msg}', 0)
        return {"status": "error", "message": error_msg}


PARTY_PERFORMANCE_SYNC_SPECS = (
    {
        'view': 'vw_party_design_info',
        'model': PartyDesignAverageDeliveryDaysSnapshot,
        'required': ('design_id', 'design_code', 'party', 'average_delivery_days'),
    },
    {
        'view': 'vw_party_order_accept_cancel_and_delivered_frequency',
        'model': PartyOrderAcceptCancelDeliverySnapshot,
        'required': ('supplier', 'order_wt', 'accepted_wt', 'cancelled_wt', 'delivered_wt'),
        'month_with_year': True,
    },
    {
        'view': 'vw_party_design_allocation_location_info',
        'model': PartyDesignLocationAllocationSnapshot,
        'required': ('party', 'total_design_count', 'delivered_weight'),
    },
    {
        'view': 'vw_cancelled_info',
        'model': PartyOrderCancellationSnapshot,
        'required': ('supplier', 'order_no', 'order_wt', 'cancelled_wt'),
    },
    {
        'view': 'vw_party_mc_and_stone_value_allocation',
        'model': PartyMcStoneValueAllocationSnapshot,
        'required': ('party', 'total_mc_value', 'stone_value'),
    },
    {
        'view': 'vw_party_hallmark_pass_and_fail_info',
        'model': PartyHallmarkPassFailSnapshot,
        'required': ('party', 'make', 'hm_issue_pcs', 'hm_passed_pcs', 'hm_failed_pcs'),
    },
    {
        'view': 'vw_party_ro_wise_delivery_info',
        'model': PartyRoWiseDeliverySnapshot,
        'required': ('party', 'delivery_ro', 'delivered_weight'),
    },
    {
        'view': 'vw_order_info_v2',
        'model': PartyOrderLifecycleSnapshot,
        'required': ('party', 'order_number', 'order_weight', 'production_weight', 'delivered_weight'),
    },
    {
        'view': 'vw_party_qc_pass_and_fail_info',
        'model': PartyQcPassFailSnapshot,
        'required': ('party', 'make', 'qc_issue_pcs', 'qc_passed_pcs', 'qc_failed_pcs'),
    },
)


PARTY_PERFORMANCE_COLUMN_ALIASES = {
    'design_code': ('design_no',),
    'order_type': ('order_type_description',),
    'provision_type': ('order_request_type_description',),
    'party': ('supplier_name',),
    'party_type': ('partytype', 'party_tpe'),
    'total_design_count': ('total_design_count', 'design_count'),
    'total_metal_weight': ('total_metal_value',),
    'hallmarking_center': ('hallmark_center',),
    'hm_issue_pcs': ('hm_issue_total_pieces', 'hm_issue_pieces'),
    'hm_issue_wt': ('hm_issue_total_weight',),
    'hm_passed_pcs': ('hm_passed_total_pieces', 'hm_passed_pieces'),
    'hm_passed_wt': ('hm_passed_total_weight',),
    'hm_failed_pcs': ('hm_failed_total_pieces', 'hm_failed_pieces'),
    'hm_failed_wt': ('hm_failed_total_weight',),
    'qc_issue_pcs': ('qc_issue_total_pieces', 'qc_issue_pieces'),
    'qc_issue_wt': ('qc_issue_total_weight',),
    'qc_passed_pcs': ('qc_passed_total_pieces', 'qc_passed_pieces'),
    'qc_passed_wt': ('qc_passed_total_weight',),
    'qc_failed_pcs': ('qc_failed_total_pieces', 'qc_failed_pieces'),
    'qc_failed_wt': ('qc_failed_total_weight',),
}


def _normalise_party_sync_column(value):
    return ''.join(character for character in str(value or '').lower() if character.isalnum())


def _party_sync_month_number(value):
    if value is None:
        return None
    month_names = {
        'jan': 1, 'feb': 2, 'mar': 3, 'apr': 4, 'may': 5, 'jun': 6,
        'jul': 7, 'aug': 8, 'sep': 9, 'oct': 10, 'nov': 11, 'dec': 12,
    }
    return month_names.get(str(value).strip().lower()[:3])


def _party_sync_month_with_year(month, year):
    if month is None or year is None:
        return month
    month_text = str(month).strip()
    year_text = str(year).strip()
    if not month_text or not year_text or year_text in month_text:
        return month
    return f'{month_text} {year_text}'


def _map_party_performance_rows(spec, rows, source_columns, snapshot_date, offset):
    model = spec['model']
    view_name = spec['view']
    required_columns = spec['required']
    source_lookup = {
        _normalise_party_sync_column(column): column
        for column in source_columns
    }
    model_columns = [
        column.name for column in model.__table__.columns
        if column.name not in {'id', 'snapshot_date', 'source_file', 'imported_at'}
    ]
    non_nullable_columns = {
        column.name for column in model.__table__.columns
        if not column.nullable
        and column.name not in {'id', 'snapshot_date', 'source_file', 'imported_at'}
    }
    generated_columns = {'source_row_number', 'month_number'}
    field_sources = {}

    for column_name in model_columns:
        if column_name in generated_columns:
            continue
        candidates = (column_name,) + PARTY_PERFORMANCE_COLUMN_ALIASES.get(column_name, ())
        source_name = next(
            (
                source_lookup[_normalise_party_sync_column(candidate)]
                for candidate in candidates
                if _normalise_party_sync_column(candidate) in source_lookup
            ),
            None,
        )
        if source_name:
            field_sources[column_name] = source_name

    missing = [column for column in required_columns if column not in field_sources]
    if missing:
        raise ValueError(
            f"ext_view.{view_name} is missing required mapped columns: {', '.join(missing)}"
        )

    mapped_rows = []
    for row_number, row in enumerate(rows, start=offset + 1):
        mapped = {
            column_name: row.get(source_name)
            for column_name, source_name in field_sources.items()
        }
        if 'source_row_number' in model_columns:
            mapped['source_row_number'] = row_number
        if 'month_number' in model_columns:
            mapped['month_number'] = _party_sync_month_number(mapped.get('month'))
        if spec.get('month_with_year') and 'month' in mapped:
            year_source = source_lookup.get('year')
            mapped['month'] = _party_sync_month_with_year(
                mapped.get('month'),
                row.get(year_source) if year_source else None,
            )
        mapped['snapshot_date'] = snapshot_date
        mapped['source_file'] = f'ext_view.{view_name}'

        empty_required = [
            column for column in non_nullable_columns
            if mapped.get(column) is None or str(mapped.get(column)).strip() == ''
        ]
        if empty_required:
            raise ValueError(
                f"ext_view.{view_name} row {row_number} has empty required values: "
                f"{', '.join(empty_required)}"
            )
        mapped_rows.append(mapped)

    return mapped_rows


def _fetch_party_performance_source(spec, max_attempts, batch_size):
    view_name = spec['view']
    # Source views do not share a unique key. Order by the full row so that
    # ties contain identical data and can safely cross a page boundary.
    query = sql.SQL('''
        SELECT source.* FROM {}.{} AS source
        ORDER BY to_jsonb(source)::text COLLATE "C"
        LIMIT %s OFFSET %s
    ''').format(
        sql.Identifier('ext_view'),
        sql.Identifier(view_name),
    )
    snapshot_date = date.today()
    offset = 0
    while True:
        for attempt in range(1, max_attempts + 1):
            conn = None
            try:
                conn = get_external_db_connection()
                conn.set_session(readonly=True, autocommit=False)
                with conn.cursor() as settings_cursor:
                    settings_cursor.execute('SET LOCAL statement_timeout = 0')
                    # Some source functions use unqualified Crystal table names.
                    settings_cursor.execute('SET LOCAL search_path TO crystal, ext_view, public')
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    cur.execute(query, (batch_size, offset))
                    rows = cur.fetchall()
                    source_columns = [description.name for description in cur.description]
                break
            except (psycopg2.OperationalError, psycopg2.InterfaceError, psycopg2.errors.SerializationFailure) as error:
                logger.warning(
                    'Party Performance ext_view.%s offset %s attempt %s/%s failed: %s',
                    view_name, offset, attempt, max_attempts, error,
                )
                if attempt == max_attempts:
                    raise RuntimeError(
                        f'Failed fetching ext_view.{view_name} at offset {offset} '
                        f'after {max_attempts} attempts: {error}'
                    ) from error
            finally:
                if conn is not None:
                    conn.close()
            time.sleep(5)
        if attempt > 1:
            logger.info(
                'Party Performance ext_view.%s offset %s attempt %s/%s succeeded: fetched %s rows',
                view_name, offset, attempt, max_attempts, len(rows),
            )
        mapped = _map_party_performance_rows(spec, rows, source_columns, snapshot_date, offset)
        if mapped:
            yield mapped
        if len(rows) < batch_size:
            return
        offset += len(rows)


def _sync_party_performance_specs_once(
    specs,
    task_type,
    progress_range=(0, 100),
    is_subtask=False,
    max_attempts=1,
    *,
    batch_size,
):
    def emit(status, message, progress):
        emit_combined_sync_update(
            status, message, progress, task_type, progress_range, is_subtask
        )

    try:
        emit(
            'processing',
            f'Starting Party Performance Matrix Sync '
            f'({max_attempts} attempts per batch)...',
            5,
        )
        # Serialize overlapping refreshes without blocking reads of the committed snapshots.
        tables = sorted({spec['model'].__tablename__ for spec in specs})
        db.session.execute(text("SET LOCAL lock_timeout = '15s'"))
        db.session.execute(text(f"LOCK TABLE {', '.join(tables)} IN SHARE ROW EXCLUSIVE MODE"))
        counts = {}
        total_specs = len(specs)
        for index, spec in enumerate(specs, start=1):
            view_name = spec['view']
            progress = 5 + int((index - 1) / total_specs * 90)
            emit('processing', f'Fetching ext_view.{view_name} ({index}/{total_specs})...', progress)
            started_at = time.monotonic()
            logger.info('Party Performance segment %s/%s: reading ext_view.%s',
                        index, total_specs, view_name)
            model = spec['model']
            loaded = 0
            db.session.query(model).delete(synchronize_session=False)
            for batch in _fetch_party_performance_source(spec, max_attempts, batch_size):
                db.session.bulk_insert_mappings(model, batch)
                loaded += len(batch)
            logger.info(
                'Party performance source ext_view.%s staged %s rows in %.2f seconds',
                view_name,
                loaded,
                time.monotonic() - started_at,
            )
            counts[model.__tablename__] = loaded
            emit(
                'processing',
                f'Loaded {model.__tablename__} ({index}/{total_specs})...',
                5 + int(index / total_specs * 90),
            )

        emit('processing', 'Committing all Party Performance snapshots...', 95)
        db.session.commit()
        logger.info('Party Performance Matrix sync committed %s snapshots and %s rows.',
                    len(counts), sum(counts.values()))

        try:
            clear_report_cache(redis_client)
            cache_message = ' Cache cleared.'
        except Exception as cache_error:
            logger.error('Failed to clear cache during Party Performance Matrix sync: %s', cache_error)
            cache_message = ' Cache clear failed.'

        total_rows = sum(counts.values())
        emit('success', f'Sync completed! {total_rows} records updated.{cache_message}', 100)
        return {'status': 'success', 'count': total_rows, 'counts': counts}
    except Exception as error:
        db.session.rollback()
        error_message = str(error)
        logger.exception(
            'Party Performance Matrix Sync failed; local snapshot changes rolled back: %s',
            error_message,
        )
        return {'status': 'error', 'message': error_message}


def _sync_party_performance_specs(
    specs,
    task_type,
    progress_range=(0, 100),
    is_subtask=False,
    *,
    batch_size=2_000,
):
    result = _sync_party_performance_specs_once(
        specs, task_type, progress_range, is_subtask, max_attempts=3, batch_size=batch_size,
    )
    if result.get('status') != 'success':
        emit_combined_sync_update(
            'error', result.get('message', 'Unknown synchronization error'), 0,
            task_type, progress_range, is_subtask,
        )
    return result


def sync_party_design_average_delivery_days_task(task_type_override=None, progress_range=(0, 100), is_subtask=False) -> Dict[str, Any]:
    """Backward-compatible single-source sync using the renamed design view."""
    return _sync_party_performance_specs(
        PARTY_PERFORMANCE_SYNC_SPECS[:1],
        task_type_override or 'party_design_average_delivery_days',
        progress_range,
        is_subtask,
    )


def sync_party_order_accept_cancel_delivery_task(task_type_override=None, progress_range=(0, 100), is_subtask=False) -> Dict[str, Any]:
    specs = tuple(spec for spec in PARTY_PERFORMANCE_SYNC_SPECS
                  if spec['model'] is PartyOrderAcceptCancelDeliverySnapshot)
    return _sync_party_performance_specs(
        specs, task_type_override or 'party_order_accept_cancel_delivery',
        progress_range, is_subtask,
    )


def sync_party_performance_matrix_task(task_type_override=None, progress_range=(0, 100), is_subtask=False) -> Dict[str, Any]:
    return _sync_party_performance_specs(
        PARTY_PERFORMANCE_SYNC_SPECS,
        task_type_override or 'party_performance_matrix',
        progress_range,
        is_subtask,
        batch_size=30_000,
    )


def sync_location_wise_old_gold_settlement_transfer_task(task_type_override=None, progress_range=(0, 100), is_subtask=False) -> Dict[str, Any]:
    conn = None
    TASK_TYPE = task_type_override or 'location_wise_old_gold_settlement_transfer'

    def emit(status, message, progress):
        emit_combined_sync_update(status, message, progress, TASK_TYPE, progress_range, is_subtask)

    try:
        emit('processing', 'Starting Location-wise Old Gold Settlement & Transfer Sync...', 5)
        conn = get_kjch_db_connection()
        cur = conn.cursor(cursor_factory=RealDictCursor)

        emit('processing', 'Fetching data from KJCH database...', 20)
        query = """
            SELECT 
                transdate,
                locationname,
                office,
                division,
                groupname,
                purity,
                grwt,
                stwt,
                netwt,
                settlementmode,
                "intransit_grwt" AS intransit_grwt,
                transfer_grwt,
                transfer_stwt,
                transfer_netwt,
                locationtype
            FROM "muziris"."bi_oldpurchasedtls"
        """

        start_time = time.time()
        cur.execute("SET statement_timeout = 0")
        cur.execute(query)
        rows = cur.fetchall()

        duration = time.time() - start_time
        logger.info(f"LocationWiseOldGoldSettlementTransfer query took {duration:.2f} seconds.")
        emit('processing', f'Fetched {len(rows)} records in {int(duration)}s. Updating local snapshot database...', 50)

        LocationWiseOldGoldSettlementTransferSnapshot.__table__.create(db.engine, checkfirst=True)
        db.session.query(LocationWiseOldGoldSettlementTransferSnapshot).delete()

        def parse_date(val):
            if not val:
                return None
            if isinstance(val, date):
                return val
            if isinstance(val, datetime):
                return val.date()
            if isinstance(val, str):
                for fmt in ('%Y-%m-%d', '%d-%m-%Y', '%d/%m/%Y', '%Y/%m/%d'):
                    try:
                        return datetime.strptime(val.strip(), fmt).date()
                    except ValueError:
                        pass
            return None

        def to_float(val):
            try:
                return float(val or 0.0)
            except (ValueError, TypeError):
                return 0.0

        new_records = []
        updated_at = datetime.utcnow()
        for r in rows:
            new_records.append({
                'transdate': parse_date(r.get('transdate') or r.get('TransDate')),
                'locationname': str(r.get('locationname') or r.get('LocationName') or '').strip(),
                'office': str(r.get('office') or r.get('Office') or '').strip(),
                'division': str(r.get('division') or r.get('Division') or '').strip(),
                'groupname': str(r.get('groupname') or r.get('GroupName') or '').strip(),
                'purity': str(r.get('purity') or r.get('Purity') or '').strip(),
                'grwt': to_float(r.get('grwt') or r.get('GrWt') or r.get('gross_wt')),
                'stwt': to_float(r.get('stwt') or r.get('StWt') or r.get('stone_wt')),
                'netwt': to_float(r.get('netwt') or r.get('NetWt') or r.get('net_wt')),
                'settlementmode': str(r.get('settlementmode') or r.get('SettlementMode') or '').strip(),
                'intransit_grwt': to_float(r.get('intransit_grwt')),
                'transfer_grwt': to_float(r.get('transfer_grwt') or r.get('TransferGrWt') or r.get('transfer_gross_wt')),
                'transfer_stwt': to_float(r.get('transfer_stwt') or r.get('TransferStWt') or r.get('transfer_stone_wt')),
                'transfer_netwt': to_float(r.get('transfer_netwt') or r.get('TransferNetWt') or r.get('transfer_net_wt')),
                'locationtype': str(r.get('locationtype') or r.get('LocationType') or '').strip(),
                'updated_at': updated_at
            })

        if new_records:
            chunk_size = 5000
            for i in range(0, len(new_records), chunk_size):
                db.session.bulk_insert_mappings(LocationWiseOldGoldSettlementTransferSnapshot, new_records[i:i + chunk_size])

        db.session.commit()

        try:
            cache_pattern = 'location_wise_old_gold_report:*'
            cache_keys = list(redis_client.scan_iter(match=cache_pattern, count=500))
            if cache_keys:
                for start in range(0, len(cache_keys), 500):
                    redis_client.delete(*cache_keys[start:start + 500])
            cache_msg = f" Report cache cleared ({len(cache_keys)} keys)."
        except Exception as ce:
            logger.error(f"Failed to clear cache during LocationWiseOldGoldSettlementTransfer sync: {ce}")
            cache_msg = " Report cache clear failed; snapshot-versioned keys will prevent stale data."

        emit('success', f'Sync completed! {len(rows)} records updated.{cache_msg}', 100)
        return {"status": "success", "count": len(rows)}
    except Exception as e:
        db.session.rollback()
        error_msg = str(e)
        logger.error(f"LocationWiseOldGoldSettlementTransfer Sync error: {error_msg}")
        emit('error', f'Sync failed: {error_msg}', 0)
        return {"status": "error", "message": error_msg}
    finally:
        if conn: conn.close()


def sync_weekly_delivery_order_summary_task(task_type_override=None, progress_range=(0, 100), is_subtask=False) -> Dict[str, Any]:
    conn = None
    task_type = task_type_override or 'weekly_delivery_order_summary'

    def emit(status, message, progress):
        emit_combined_sync_update(
            status,
            message,
            progress,
            task_type,
            progress_range,
            is_subtask,
        )

    def normalize_key(key):
        return str(key).strip().lower().replace(' ', '_')

    def normalized_row(row):
        return {
            normalize_key(key): value
            for key, value in row.items()
        }

    def parse_delivery_week(value):
        if not value:
            return None
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value

        raw_value = str(value).strip()
        candidates = [raw_value, raw_value[:10]]
        for candidate in candidates:
            for date_format in ('%Y-%m-%d', '%d-%m-%Y', '%d/%m/%Y', '%Y/%m/%d'):
                try:
                    return datetime.strptime(candidate, date_format).date()
                except ValueError:
                    continue
        return None

    def decimal_value(value):
        try:
            return Decimal(str(value or 0))
        except (InvalidOperation, TypeError, ValueError):
            return Decimal('0')

    try:
        emit('processing', 'Starting Weekly Delivery Order Summary Sync...', 5)
        conn = get_external_db_connection()
        cursor = conn.cursor(cursor_factory=RealDictCursor)
        cursor.execute('SET statement_timeout = 0')

        emit('processing', 'Fetching ext_view.vw_weekly_delivery_order_details...', 20)
        started_at = time.time()
        cursor.execute('SELECT * FROM ext_view.vw_weekly_delivery_order_details')
        source_columns = {normalize_key(column.name) for column in cursor.description}
        required_columns = {
            'classification', 'make', 'collection', 'party', 'purity',
            'order_type', 'order_request_type', 'delivery_week', 'weight',
            'hallmark_completed_weight', 'qc_completed_weight',
        }
        missing_columns = sorted(required_columns - source_columns)
        if missing_columns:
            raise ValueError(
                'Source view is missing required columns: '
                + ', '.join(missing_columns)
            )
        source_rows = cursor.fetchall()
        duration = time.time() - started_at

        emit(
            'processing',
            f'Fetched {len(source_rows):,} records in {duration:.1f}s. Updating snapshot...',
            55,
        )

        WeeklyDeliveryOrderSummarySnapshot.__table__.create(db.engine, checkfirst=True)
        db.session.query(WeeklyDeliveryOrderSummarySnapshot).delete()

        updated_at = datetime.utcnow()
        records = []
        invalid_week_count = 0
        for source_row in source_rows:
            row = normalized_row(source_row)
            delivery_week = parse_delivery_week(row.get('delivery_week'))
            if delivery_week is None:
                invalid_week_count += 1
                continue
            records.append({
                'classification': str(row.get('classification') or '').strip(),
                'make': str(row.get('make') or '').strip(),
                'collection': str(row.get('collection') or '').strip(),
                'party': str(row.get('party') or '').strip(),
                'purity': str(row.get('purity') or '').strip(),
                'order_type': str(row.get('order_type') or '').strip(),
                'order_request_type': str(row.get('order_request_type') or '').strip(),
                'delivery_week': delivery_week,
                'weight': decimal_value(row.get('weight')),
                'hallmark_completed_weight': decimal_value(
                    row.get('hallmark_completed_weight')
                ),
                'qc_completed_weight': decimal_value(row.get('qc_completed_weight')),
                'updated_at': updated_at,
            })

        for start in range(0, len(records), 5000):
            db.session.bulk_insert_mappings(
                WeeklyDeliveryOrderSummarySnapshot,
                records[start:start + 5000],
            )
        db.session.commit()

        skipped_message = (
            f' {invalid_week_count:,} records skipped due to an invalid delivery week.'
            if invalid_week_count else ''
        )
        emit(
            'success',
            f'Sync completed! {len(records):,} records updated.{skipped_message}',
            100,
        )
        return {
            'status': 'success',
            'count': len(records),
            'skipped': invalid_week_count,
        }
    except Exception as exc:
        db.session.rollback()
        logger.exception('Weekly Delivery Order Summary sync failed')
        emit('error', f'Sync failed: {exc}', 0)
        return {'status': 'error', 'message': str(exc)}
    finally:
        if conn:
            conn.close()


def sync_party_make_capacity_details_task(task_type_override=None, progress_range=(0, 100), is_subtask=False) -> Dict[str, Any]:
    TASK_TYPE = task_type_override or 'party_make_capacity_details'

    def emit(status, message, progress):
        emit_combined_sync_update(status, message, progress, TASK_TYPE, progress_range, is_subtask)

    def to_decimal(val):
        if val is None or val == '':
            return Decimal('0')
        try:
            return Decimal(str(val))
        except (InvalidOperation, ValueError, TypeError):
            return Decimal('0')

    def to_int(val):
        if val is None or val == '':
            return 0
        try:
            return int(val)
        except (ValueError, TypeError):
            return 0

    max_attempts = 50  # Initial attempt plus 49 retries.
    for attempt in range(1, max_attempts + 1):
        conn = None
        try:
            emit('processing', f'Starting Party Make Capacity Details Sync (Attempt {attempt}/{max_attempts})...', 5)

            conn = get_external_db_connection()
            conn.set_session(readonly=True, autocommit=False)
            with conn.cursor() as settings_cursor:
                settings_cursor.execute("SET LOCAL statement_timeout = '3min'")

            emit('processing', 'Fetching data from Azure PostgreSQL...', 20)
            started_at = time.monotonic()
            today = date.today()
            now = datetime.utcnow()
            loaded = 0
            batch_size = 10
            with conn.cursor(name='party_make_capacity_sync', cursor_factory=RealDictCursor) as cursor:
                cursor.execute("SELECT * FROM ext_view.vw_party_make_capacity_details")
                source_rows = cursor.fetchmany(batch_size)
                PartyMakeCapacityDetailsSnapshot.__table__.create(db.engine, checkfirst=True)

                db.session.execute(text("SET LOCAL lock_timeout = '15s'"))
                db.session.execute(text("SET LOCAL statement_timeout = '3min'"))
                db.session.execute(text(
                    'LOCK TABLE party_make_capacity_details_snapshot IN SHARE ROW EXCLUSIVE MODE'
                ))
                db.session.query(PartyMakeCapacityDetailsSnapshot).delete(synchronize_session=False)
                emit('processing', 'Updating the local capacity snapshot in batches...', 50)
                next_progress_log = time.monotonic() + 30

                while source_rows:
                    records = []
                    for row in source_rows:
                        delivered_pcs = row.get('delivered_pcs', row.get('delivered_pieces'))
                        delivered_wt = row.get('delivered_wt', row.get('delivered_weight'))
                        records.append({
                            'supplier': str(row.get('supplier') or '').strip(),
                            'make': str(row.get('make') or '').strip(),
                            'party_capacity_kg': to_decimal(row.get('party_capacity_kg')),
                            'actual_capacity_kg': to_decimal(row['actual_capacity_kg']) if row.get('actual_capacity_kg') is not None else None,
                            'current_capacity': to_decimal(row.get('current_capacity')),
                            'correction_pcs': to_int(row['correction_pcs']) if row.get('correction_pcs') is not None else None,
                            'make_owner': str(row['make_owner']).strip() if row.get('make_owner') is not None else None,
                            'collection_owner': str(row['collection_owner']).strip() if row.get('collection_owner') is not None else None,
                            'collection_owner_emp_code': str(row['collection_owner_emp_code']).strip() if row.get('collection_owner_emp_code') is not None else None,
                            'make_owner_emp_code': str(row['make_owner_emp_code']).strip() if row.get('make_owner_emp_code') is not None else None,
                            'correction_wt': to_decimal(row['correction_wt']) if row.get('correction_wt') is not None else None,
                            'is_orders': row.get('is_orders'),
                            'order_ro': str(row.get('order_ro') or '').strip(),
                            'location': str(row.get('location') or '').strip(),
                            'provision_type': str(row.get('provision_type') or '').strip(),
                            'branch_type': str(row.get('branch_type') or '').strip(),
                            'is_msme': bool(row.get('is_msme')),
                            'group_name': str(row.get('group') or '').strip(),
                            'purity': str(row.get('purity') or '').strip(),
                            'division': str(row.get('division') or '').strip(),
                            'classification': str(row.get('classification') or '').strip(),
                            'collection': str(row.get('collection') or '').strip(),
                            'order_type': str(row.get('order_type') or '').strip(),
                            'order_request_type': str(row.get('order_request_type') or '').strip(),
                            'process_pending_pcs': to_int(row.get('process_pending_pcs')),
                            'process_pending_wt': to_decimal(row.get('process_pending_wt')),
                            'barcode_pending_pcs': to_int(row.get('barcode_pending_pcs')),
                            'barcode_pending_wt': to_decimal(row.get('barcode_pending_wt')),
                            'hallmark_pending_pcs': to_int(row.get('hallmark_pending_pcs')),
                            'hallmark_pending_wt': to_decimal(row.get('hallmark_pending_wt')),
                            'qc_issue_pending_pcs': to_int(row.get('qc_issue_pending_pcs')),
                            'qc_issue_pending_wt': to_decimal(row.get('qc_issue_pending_wt')),
                            'qc_complete_pending_pcs': to_int(row.get('qc_complete_pending_pcs')),
                            'qc_complete_pending_wt': to_decimal(row.get('qc_complete_pending_wt')),
                            'invoice_pending_pcs': to_int(row.get('invoice_pending_pcs')),
                            'invoice_pending_wt': to_decimal(row.get('invoice_pending_wt')),
                            'receipt_pending_pcs': to_int(row.get('receipt_pending_pcs')),
                            'receipt_pending_wt': to_decimal(row.get('receipt_pending_wt')),
                            'delivered_pcs': to_int(delivered_pcs) if delivered_pcs is not None else None,
                            'delivered_wt': to_decimal(delivered_wt) if delivered_wt is not None else None,
                            'total_pcs': to_int(row.get('total_pcs')),
                            'total_wt': to_decimal(row.get('total_wt')),
                            'snapshot_date': today,
                            'updated_at': now,
                        })

                    db.session.bulk_insert_mappings(PartyMakeCapacityDetailsSnapshot, records)
                    loaded += len(records)
                    elapsed_at = time.monotonic()
                    if elapsed_at >= next_progress_log:
                        logger.info('Party Make Capacity Details: loaded %s rows, awaiting commit.', loaded)
                        emit('processing', f'Loaded {loaded:,} capacity records...', 70)
                        next_progress_log = elapsed_at + 30
                    source_rows = cursor.fetchmany(batch_size)

            db.session.commit()
            logger.info('Synced %s Party Make Capacity Details rows in %.2f seconds.',
                        loaded, time.monotonic() - started_at)
            emit('success', f'Sync completed! {loaded:,} records updated.', 100)
            return {'status': 'success', 'count': loaded}
        except Exception as exc:
            db.session.rollback()
            logger.exception('Party Make Capacity Details sync failed (attempt %s/%s)', attempt, max_attempts)
            if attempt == max_attempts:
                message = f'Sync failed after {max_attempts} attempts: {exc}'
                emit('error', message, 0)
                return {'status': 'error', 'message': message}
            emit('processing', f'Attempt {attempt}/{max_attempts} failed. Retrying in 5s...', 0)
        finally:
            if conn:
                try:
                    conn.close()
                except Exception:
                    logger.warning('Failed to close capacity sync source connection', exc_info=True)
        time.sleep(5)


def sync_sales_stock_composition_analysis_task(task_type_override=None, progress_range=(0, 100), is_subtask=False) -> Dict[str, Any]:
    TASK_TYPE = task_type_override or 'sales_stock_composition_analysis'
    batch_size = 30000

    def emit(status, message, progress):
        emit_combined_sync_update(status, message, progress, TASK_TYPE, progress_range, is_subtask)

    def to_decimal(val):
        if val is None or val == '':
            return Decimal('0')
        try:
            return Decimal(str(val))
        except (InvalidOperation, ValueError, TypeError):
            return Decimal('0')

    def to_int(val):
        if val is None or val == '':
            return None
        try:
            return int(val)
        except (ValueError, TypeError):
            return None

    def to_str(val):
        return str(val).strip() if val is not None else None

    max_attempts = 5
    for attempt in range(1, max_attempts + 1):
        source_rows = None
        try:
            emit('processing', f'Starting Sales & Stock Composition Analysis Sync (Attempt {attempt}/{max_attempts})...', 5)

            # Determine expected total from existing snapshot before delete
            total_expected = 0
            try:
                SalesStockCompositionAnalysisSnapshot.__table__.create(db.engine, checkfirst=True)
                existing_count = db.session.query(SalesStockCompositionAnalysisSnapshot).count()
                if isinstance(existing_count, (int, float)) and existing_count > 0:
                    total_expected = int(existing_count)
            except Exception:
                total_expected = 0

            def calc_progress(count):
                if total_expected and total_expected > 0:
                    ratio = min(1.0, count / float(total_expected))
                    p = 20 + int(ratio * 72)
                    return min(max(p, 20), 92)
                else:
                    batches = count / float(batch_size) if batch_size else 0
                    p = 20 + int(72 * (1.0 - (0.5 ** batches)))
                    return min(max(p, 20), 92)

            started_at = time.time()
            synced_count = 0

            def source_progress(message):
                logger.warning(message)
                emit('processing', message, calc_progress(synced_count))

            emit('processing', f'Reading summary in resumable {batch_size:,}-row pages...', 20)
            source_rows = composition_source_rows(
                get_external_db_connection, batch_size=batch_size, progress=source_progress)

            SalesStockCompositionAnalysisSnapshot.__table__.create(db.engine, checkfirst=True)
            db.session.query(SalesStockCompositionAnalysisSnapshot).delete()

            now = datetime.utcnow()
            records = []
            for row in source_rows:
                report_date = row.get('max_trans_date')
                if isinstance(report_date, datetime):
                    report_date = report_date.date()
                first_date = row.get('min_trans_date')
                if isinstance(first_date, datetime):
                    first_date = first_date.date()
                records.append({
                    'source_id': to_int(row.get('id')),
                    'date': report_date,
                    'min_trans_date': first_date,
                    'branch_id': to_int(row.get('branch_id')),
                    'location_group': to_str(row.get('location_group', row.get('Location_group'))),
                    'branch_type': to_str(row.get('branch_type', row.get('Branch_type'))),
                    'branch_status': to_str(row.get('branch_status', row.get('Branch_status'))),
                    'location_name': to_str(row.get('location')),
                    'state_name': to_str(row.get('state_name')),
                    'item_definition_id': to_int(row.get('item_definition_id')),
                    'make': to_str(row.get('make')),
                    'make_id': to_int(row.get('make_id')),
                    'master_collection': to_str(row.get('master_collection')),
                    'master_collection_id': to_int(row.get('master_collection_id')),
                    'collection': to_str(row.get('collection')),
                    'collection_id': to_int(row.get('collection_id')),
                    'sub_section': to_str(row.get('sub_section')),
                    'sub_section_id': to_int(row.get('sub_section_id')),
                    'classification': to_str(row.get('classification')),
                    'classification_id': to_int(row.get('classification_id')),
                    'section': to_str(row.get('section')),
                    'section_id': to_int(row.get('section_id')),
                    'type': to_str(row.get('type')),
                    'type_id': to_int(row.get('type_id')),
                    'group': to_str(row.get('group')),
                    'group_id': to_int(row.get('group_id')),
                    'group_category': to_str(row.get('group_category')),
                    'group_category_id': to_int(row.get('group_category_id')),
                    'sub_classification': to_str(row.get('sub_classification')),
                    'sub_classification_id': to_int(row.get('sub_classification_id')),
                    'division': to_str(row.get('division')),
                    'division_id': to_int(row.get('division_id')),
                    'purity': to_decimal(row.get('purity')),
                    'purity_id': to_int(row.get('purity_id')),
                    'gender': to_str(row.get('gender')),
                    'gender_id': to_int(row.get('gender_id')),
                    'screw_type': to_str(row.get('screw_type')),
                    'screw_type_id': to_int(row.get('screw_type_id')),
                    'wide_range': to_str(row.get('wide_range')),
                    'wide_range_id': to_int(row.get('wide_range_id')),
                    'size_label': to_str(row.get('size')),
                    'size_unit': to_str(row.get('size_unit')),
                    'size_id': to_int(row.get('size_id')),
                    # Retain the snapshot column for the design-level contributor key.
                    'barcode': to_str(row.get('design_no')),
                    'gross_weight': to_decimal(row.get('gross_weight')),
                    'net_weight': to_decimal(row.get('net_weight')),
                    'barcode_total_cost': to_decimal(row.get('barcode_total_cost')),
                    'purchase_cost': to_decimal(row.get('purchase_cost')),
                    'purchase_board_rate': to_decimal(row.get('purchase_board_rate')),
                    'pieces': to_decimal(row['pieces']) if row.get('pieces') is not None else None,
                    'provision_qty': to_decimal(row.get('provision_qty')),
                    'weight': to_decimal(row.get('weight')),
                    'provision_weight': to_decimal(row.get('provision_weight')),
                    'inshop_weight': to_decimal(row['inshop_weight']) if row.get('inshop_weight') is not None else None,
                    'report_group': to_str(row.get('report_group')),
                    'invoice_type': to_str(row.get('invoice_type')),
                    'trans_type': to_str(row.get('trans_type')),
                    'l1_category': to_str(row.get('l1_category')),
                    'l2_category_type': to_str(row.get('l2_category_type')),
                    'l3_category_code': to_str(row.get('l3_category_code')),
                    'purchase_metal_value': to_decimal(row.get('purchase_metal_value')),
                    'purchase_mc_value': to_decimal(row.get('purchase_mc_value')),
                    'sale_mc_value': to_decimal(row.get('sale_mc_value')),
                    'gross_mc_value': to_decimal(row.get('gross_mc_value')),
                    'rate_tsk': to_decimal(row.get('rate_tsk')),
                    'turn_over': to_decimal(row.get('turn_over')),
                    'tsk': to_decimal(row.get('tsk')),
                    'total_tsk': to_decimal(row.get('total_tsk')),
                    'tax_app_trans_amount': to_decimal(row.get('tax_app_trans_amount')),
                    'total_tsk_plusit_charge': to_decimal(row.get('total_tsk_plusit_charge')),
                    'dhanteras_advance_yn': to_str(row.get('dhanteras_advance_yn')),
                    'dhanteras_red_benefit_yn': to_str(row.get('dhanteras_red_benefit_yn')),
                    'anbaana_advance_yn': to_str(row.get('anbaana_advance_yn')),
                    'anbaana_red_benefit_yn': to_str(row.get('anbaana_red_benefit_yn')),
                    'myk_sourced_yn': to_str(row.get('myk_sourced_yn')),
                    'ornament_category': to_str(row.get('ornament_category')),
                    'last_updated_at': row.get('last_updated_at'),
                    'uid': to_str(row.get('uid')),
                    'synced_at': now
                })
                if len(records) == batch_size:
                    db.session.bulk_insert_mappings(SalesStockCompositionAnalysisSnapshot, records)
                    synced_count += len(records)
                    records = []
                    current_p = calc_progress(synced_count)
                    if total_expected and total_expected > 0:
                        pct = min(100, int((synced_count / float(total_expected)) * 100))
                        message = f'Transferred {synced_count:,} / {total_expected:,} records ({pct}%) in {time.time() - started_at:.1f}s; awaiting full sync commit.'
                    else:
                        message = f'Transferred {synced_count:,} records in {time.time() - started_at:.1f}s; awaiting full sync commit.'
                    logger.info(message)
                    emit('processing', message, current_p)

            if records:
                db.session.bulk_insert_mappings(SalesStockCompositionAnalysisSnapshot, records)
                synced_count += len(records)
                records = []
                current_p = calc_progress(synced_count)
                if total_expected and total_expected > 0:
                    pct = min(100, int((synced_count / float(total_expected)) * 100))
                    message = f'Transferred {synced_count:,} / {total_expected:,} records ({pct}%) in {time.time() - started_at:.1f}s; preparing commit...'
                else:
                    message = f'Transferred {synced_count:,} records in {time.time() - started_at:.1f}s; preparing commit...'
                logger.info(message)
                emit('processing', message, current_p)

            emit('processing', f'Committing {synced_count:,} transferred records...', 95)
            db.session.commit()

            emit('success', f'Sync completed! {synced_count:,} records updated.', 100)
            return {'status': 'success', 'count': synced_count}
        except Exception as exc:
            db.session.rollback()
            logger.exception('Sales Stock Composition Analysis sync failed (attempt %s/%s)', attempt, max_attempts)
            if isinstance(exc, CompositionSourceError) or attempt == max_attempts:
                message = f'Sync failed: {exc}'
                emit('error', message, 0)
                return {'status': 'error', 'message': message}
            emit('processing', f'Attempt {attempt}/{max_attempts} failed. Retrying in 5s...', 0)
        finally:
            if source_rows is not None:
                source_rows.close()
        time.sleep(5)


def sync_customer_order_analysis_task(task_type_override=None, progress_range=(0, 100), is_subtask=False) -> Dict[str, Any]:
    """
    Syncs customer order records from ext_view.vw_customer_order into the local customer_order_analysis_snapshot table.
    """
    from app.models.customer_order_analysis import CustomerOrderAnalysisSnapshot

    TASK_TYPE = task_type_override or 'customer_order_analysis'
    start_p, end_p = progress_range

    def emit(status, message, p):
        scaled = int(start_p + (p / 100.0) * (end_p - start_p))
        emit_sync_update(status, message, scaled, data_type=TASK_TYPE)

    emit('processing', 'Starting Customer Order Analysis sync...', 5)
    conn = None
    try:
        conn = get_external_db_connection()
        cursor = conn.cursor(cursor_factory=RealDictCursor)
        emit('processing', 'Connecting to external Azure PostgreSQL database...', 15)

        query = "SELECT * FROM ext_view.vw_customer_order"
        cursor.execute("SET statement_timeout = 0")
        started_at = time.time()
        cursor.execute(query)
        rows = cursor.fetchall()
        duration = time.time() - started_at

        emit('processing', f'Fetched {len(rows):,} records in {duration:.1f}s. Updating local snapshot...', 55)

        CustomerOrderAnalysisSnapshot.__table__.create(db.engine, checkfirst=True)
        db.session.query(CustomerOrderAnalysisSnapshot).delete()

        records = []
        for row in rows:
            records.append({
                'request_no': str(row.get('request_no') or '').strip(),
                'po_number': row.get('po_number'),
                'po_date': row.get('po_date'),
                'customer_order_receipt_status': row.get('customer_order_receipt_status'),
                'customer_order_status': row.get('customer_order_status'),
                'combine_order_status': row.get('combine_order_status'),
                'customer_order_approval_pending_pcs': row.get('customer_order_approval_pending_pcs'),
                'customer_order_approval_pending_wt': row.get('customer_order_approval_pending_wt'),
                'customer_delivery_pending_pcs': row.get('customer_delivery_pending_pcs'),
                'customer_delivery_pending_wt': row.get('customer_delivery_pending_wt'),
                'sooc': str(row.get('sooc') or '').strip(),
                'state': row.get('state'),
                'location': row.get('location'),
                'request_date': row.get('request_date'),
                'request_type': row.get('request_type'),
                'division': row.get('division'),
                'group_category': row.get('group_category'),
                'group': row.get('group'),
                'classification': row.get('classification'),
                'sub_classification': row.get('sub_classification'),
                'make': row.get('make'),
                'section': row.get('section'),
                'collection': row.get('collection'),
                'purity': str(row.get('purity') or '') if row.get('purity') is not None else None,
                'gender': row.get('gender'),
                'weight': row.get('weight'),
                'size': row.get('size'),
                'gross_weight': row.get('gross_weight'),
                'stone_weight': row.get('stone_weight'),
                'other_weight': row.get('other_weight'),
                'net_weight': row.get('net_weight'),
                'advance_no': row.get('advance_no'),
                'advance_date': row.get('advance_date'),
                'party_name': row.get('party_name'),
                'party_code': row.get('party_code'),
                'party_type': row.get('party_type'),
                'customer_name': row.get('customer_name'),
                'customer_phone_number': row.get('customer_phone_number'),
                'order_status': row.get('order_status'),
                'expected_delivery_date': row.get('customer_due_date'),
                'classification_owner': row.get('classification_owner'),
                'make_owner': row.get('make_owner'),
                'collection_wner': row.get('collection_wner'),
                'shop_manger': row.get('shop_manger'),
                'customer_order_type': row.get('customer_order_type'),
                'branch_type': row.get('branch_type'),
                'is_msme': row.get('is_msme'),
                're_order': row.get('re_order'),
                'order_ro': row.get('order_ro'),
                'collection_owner_emp_code': row.get('collection_owner_emp_code'),
                'make_owner_emp_code': row.get('make_owner_emp_code'),
                'classification_owner_emp_code': row.get('classification_owner_emp_code'),
                'business_head_name': row.get('business_head_name'),
                'bh_emp_code': row.get('bh_emp_code'),
                'pending_to_accepted_pcs': row.get('pending_to_accepted_pcs') or 0,
                'pending_to_accepted_wt': row.get('pending_to_accepted_wt') or 0.0,
                'process_pending_pcs': row.get('process_pending_pcs') or 0,
                'process_pending_wt': row.get('process_pending_wt') or 0.0,
                'barcode_pending_pcs': row.get('barcode_pending_pcs') or 0,
                'barcode_pending_wt': row.get('barcode_pending_wt') or 0.0,
                'hallmark_pending_pcs': row.get('hallmark_pending_pcs') or 0,
                'hallmark_pending_wt': row.get('hallmark_pending_wt') or 0.0,
                'qc_issue_pending_pcs': row.get('qc_issue_pending_pcs') or 0,
                'qc_issue_pending_wt': row.get('qc_issue_pending_wt') or 0.0,
                'qc_complete_pending_pcs': row.get('qc_complete_pending_pcs') or 0,
                'qc_complete_pending_wt': row.get('qc_complete_pending_wt') or 0.0,
                'invoice_pending_pcs': row.get('invoice_pending_pcs') or 0,
                'invoice_pending_wt': row.get('invoice_pending_wt') or 0.0,
                'receipt_pending_pcs': row.get('receipt_pending_pcs') or 0,
                'receipt_pending_wt': row.get('receipt_pending_wt') or 0.0,
                'total_pending_pcs': row.get('total_pending_pcs') or 0,
                'total_pending_wt': row.get('total_pending_wt') or 0.0,
                'branch_id': row.get('branch_id'),
            })

        for start in range(0, len(records), 5000):
            db.session.bulk_insert_mappings(
                CustomerOrderAnalysisSnapshot,
                records[start:start + 5000]
            )
        db.session.commit()

        emit('success', f'Sync completed! {len(records):,} records updated.', 100)
        return {'status': 'success', 'count': len(records)}
    except Exception as exc:
        db.session.rollback()
        logger.exception('Customer Order Analysis sync failed')
        emit('error', f'Sync failed: {exc}', 0)
        return {'status': 'error', 'message': str(exc)}
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass


def sync_customer_order_fulfilment_summary_task(task_type_override=None, progress_range=(0, 100), is_subtask=False) -> Dict[str, Any]:
    conn = None
    task_type = task_type_override or 'customer_order_fulfilment_summary'

    def emit(status, message, progress):
        emit_combined_sync_update(
            status,
            message,
            progress,
            task_type,
            progress_range,
            is_subtask,
        )

    def normalize_key(key):
        return str(key).strip().lower().replace(' ', '_')

    def normalized_row(row):
        return {normalize_key(k): v for k, v in row.items()}

    def parse_date(value):
        if not value:
            return None
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        raw = str(value).strip()
        candidates = [raw, raw[:10]]
        for candidate in candidates:
            for fmt in ('%Y-%m-%d', '%d-%m-%Y', '%d/%m/%Y', '%Y/%m/%d'):
                try:
                    return datetime.strptime(candidate, fmt).date()
                except ValueError:
                    continue
        return None

    def parse_datetime(value):
        if not value:
            return None
        if isinstance(value, datetime):
            return value
        if isinstance(value, date):
            return datetime.combine(value, datetime.min.time())
        try:
            return datetime.fromisoformat(str(value).strip())
        except Exception:
            return None

    def decimal_val(value):
        try:
            return Decimal(str(value or 0))
        except (InvalidOperation, TypeError, ValueError):
            return Decimal('0')

    def int_val(value):
        try:
            return int(float(str(value or 0)))
        except (TypeError, ValueError):
            return 0

    def bool_val(value):
        if value is True or value is False:
            return value
        val_str = str(value or '').strip().lower()
        return val_str in ('true', 't', '1', 'yes', 'y')

    try:
        emit('processing', 'Starting Customer Order Fulfilment Summary Sync...', 5)
        conn = get_external_db_connection()
        cursor = conn.cursor(cursor_factory=RealDictCursor)
        cursor.execute('SET statement_timeout = 0')

        emit('processing', 'Fetching ext_view.vw_customer_order_tracking...', 20)
        started_at = time.time()
        cursor.execute('SELECT * FROM ext_view.vw_customer_order_tracking')
        source_rows = cursor.fetchall()
        duration = time.time() - started_at

        emit(
            'processing',
            f'Fetched {len(source_rows):,} records in {duration:.1f}s. Processing snapshot...',
            50,
        )

        CustomerOrderFulfilmentSummarySnapshot.__table__.create(db.engine, checkfirst=True)
        db.session.query(CustomerOrderFulfilmentSummarySnapshot).delete()

        today = date.today()
        records = []
        for r_raw in source_rows:
            r = normalized_row(r_raw)

            req_dt = parse_datetime(r.get('request_date'))
            req_date_val = req_dt.date() if req_dt else None
            ord_date_val = parse_date(r.get('order_creation_date'))
            mgr_appr_date = parse_date(r.get('manager_approve_date'))
            coll_appr_date = parse_date(r.get('collection_owner_approve_date'))
            cust_appr_date = parse_date(r.get('customer_approve_date'))
            party_acc_date = parse_date(r.get('party_accepted_date'))
            off_delv_dt = parse_datetime(r.get('office_delivery_date'))
            off_delv_date = off_delv_dt.date() if off_delv_dt else None
            shop_delv_date = parse_date(r.get('shop_delivery_date'))
            cust_delv_date = parse_date(r.get('customer_delivery_date'))
            exp_delv_dt = parse_datetime(r.get('customer_due_date') or r.get('expected_delivery_date'))
            exp_delv_date = exp_delv_dt.date() if exp_delv_dt else None
            adv_dt = parse_datetime(r.get('advance_date'))

            ref_date = ord_date_val or req_date_val or cust_delv_date or today
            report_month = ref_date.strftime('%Y-%m')
            report_date = ref_date

            delv_cust = bool_val(r.get('delivered_to_customer'))
            delv_shop = bool_val(r.get('delivered_to_shop'))
            rec_off = bool_val(r.get('received_in_office'))

            delv_cust_pcs = int_val(r.get('delivered_to_customer_pcs'))
            delv_cust_wt = decimal_val(r.get('delivered_to_customer_wt'))
            delv_shop_pcs = int_val(r.get('delivered_to_shop_pcs'))
            delv_shop_wt = decimal_val(r.get('delivered_to_shop_wt'))
            rec_off_pcs = int_val(r.get('received_in_office_pcs'))
            rec_off_wt = decimal_val(r.get('received_in_office_wt'))

            delivered_pcs = delv_cust_pcs
            delivered_wt = delv_cust_wt

            pend_delv_pcs = int_val(r.get('pending_to_delivered_pcs'))
            pend_delv_wt = decimal_val(r.get('pending_to_delivered_wt'))

            creation_ref = ord_date_val or req_date_val
            order_ageing_days = (today - creation_ref).days if creation_ref else None

            delivery_delay_days = 0
            if exp_delv_date:
                effective_finish = cust_delv_date or today
                diff = (effective_finish - exp_delv_date).days
                delivery_delay_days = diff if diff > 0 else 0

            if delivery_delay_days <= 0:
                delay_status = 'On Time'
            elif delivery_delay_days <= 7:
                delay_status = 'Delayed'
            else:
                delay_status = 'Critical Delay'

            if delivery_delay_days <= 0:
                delay_bucket = '0 Days (On Time)'
            elif delivery_delay_days <= 3:
                delay_bucket = '1-3 Days'
            elif delivery_delay_days <= 7:
                delay_bucket = '4-7 Days'
            elif delivery_delay_days <= 14:
                delay_bucket = '8-14 Days'
            elif delivery_delay_days <= 30:
                delay_bucket = '15-30 Days'
            else:
                delay_bucket = '> 30 Days'

            def tat_days(d1, d2):
                if d1 and d2:
                    return max(0, (d1 - d2).days)
                return None

            mgr_tat = tat_days(mgr_appr_date, req_date_val)
            coll_tat = tat_days(coll_appr_date, mgr_appr_date or req_date_val)
            cust_tat = tat_days(cust_appr_date, coll_appr_date or mgr_appr_date)
            party_tat = tat_days(party_acc_date, cust_appr_date or ord_date_val)
            off_tat = tat_days(off_delv_date, party_acc_date)
            shop_tat = tat_days(shop_delv_date, off_delv_date)
            overall_tat = tat_days(cust_delv_date or today, ord_date_val or req_date_val)

            exp_vs_act = (cust_delv_date - exp_delv_date).days if (cust_delv_date and exp_delv_date) else None
            days_to_exp = (exp_delv_date - today).days if exp_delv_date else None

            order_stat = str(r.get('order_status') or '').strip()
            if delv_cust or delv_cust_pcs > 0 or cust_delv_date:
                curr_stage = 'Delivered to Customer'
            elif delv_shop or delv_shop_pcs > 0 or shop_delv_date:
                curr_stage = 'Delivered to Shop'
            elif rec_off or rec_off_pcs > 0 or off_delv_date:
                curr_stage = 'Received in Office'
            elif int_val(r.get('invoiced_pcs')) > 0:
                curr_stage = 'Invoiced'
            elif int_val(r.get('qc_passed_pcs')) > 0:
                curr_stage = 'QC Passed'
            elif int_val(r.get('hallmarked_pcs')) > 0:
                curr_stage = 'Hallmarked'
            elif int_val(r.get('barcoded_pcs')) > 0:
                curr_stage = 'Barcoded'
            elif party_acc_date or int_val(r.get('accepted_pcs')) > 0:
                curr_stage = 'Party Accepted'
            elif cust_appr_date or coll_appr_date or mgr_appr_date or int_val(r.get('approved_pcs')) > 0:
                curr_stage = 'Approved'
            elif int_val(r.get('rejected_pcs')) > 0:
                curr_stage = 'Rejected'
            elif int_val(r.get('cancelled_pcs')) > 0:
                curr_stage = 'Cancelled'
            elif order_stat:
                curr_stage = order_stat.title()
            else:
                curr_stage = 'Order Generated'

            if delv_cust or delv_cust_pcs > 0:
                delv_stat = 'Delivered to Customer'
            elif delv_shop or delv_shop_pcs > 0:
                delv_stat = 'Delivered to Shop'
            elif rec_off or rec_off_pcs > 0:
                delv_stat = 'Received in Office'
            else:
                delv_stat = 'Pending Delivery'

            w_ref = bool_val(r.get('with_reference'))
            w_ref_stat = 'With Reference' if w_ref else 'Without Reference'

            records.append({
                'location': str(r.get('location') or '').strip(),
                'total_order': int_val(r.get('total_order')),
                'order_generated_wt': decimal_val(r.get('order_generated_wt')),
                'approved_pcs': int_val(r.get('approved_pcs')),
                'approved_wt': decimal_val(r.get('approved_wt')),
                'accepted_pcs': int_val(r.get('accepted_pcs')),
                'accepted_wt': decimal_val(r.get('accepted_wt')),
                'cancelled_pcs': int_val(r.get('cancelled_pcs')),
                'cancelled_wt': decimal_val(r.get('cancelled_wt')),
                'rejected_pcs': int_val(r.get('rejected_pcs')),
                'rejected_wt': decimal_val(r.get('rejected_wt')),
                'barcoded_pcs': int_val(r.get('barcoded_pcs')),
                'barcoded_wt': decimal_val(r.get('barcoded_wt')),
                'hallmarked_pcs': int_val(r.get('hallmarked_pcs')),
                'hallmarked_wt': decimal_val(r.get('hallmarked_wt')),
                'qc_passed_pcs': int_val(r.get('qc_passed_pcs')),
                'qc_passed_wt': decimal_val(r.get('qc_passed_wt')),
                'invoiced_pcs': int_val(r.get('invoiced_pcs')),
                'invoiced_wt': decimal_val(r.get('invoiced_wt')),
                'received_in_office': rec_off,
                'received_in_office_pcs': rec_off_pcs,
                'received_in_office_wt': rec_off_wt,
                'delivered_to_shop': delv_shop,
                'delivered_to_shop_pcs': delv_shop_pcs,
                'delivered_to_shop_wt': delv_shop_wt,
                'delivered_to_customer': delv_cust,
                'delivered_to_customer_pcs': delv_cust_pcs,
                'delivered_to_customer_wt': delv_cust_wt,
                'delivered_pcs': delivered_pcs,
                'delivered_wt': delivered_wt,
                'pending_to_delivered_pcs': pend_delv_pcs,
                'pending_to_delivered_wt': pend_delv_wt,
                'pending_to_be_delivered_pcs': pend_delv_pcs,
                'pending_to_be_delivered_wt': pend_delv_wt,

                'manager_approve_date': mgr_appr_date,
                'collection_owner_approve_date': coll_appr_date,
                'customer_approve_date': cust_appr_date,
                'request_date': req_dt,
                'order_creation_date': ord_date_val,
                'party_accepted_date': party_acc_date,
                'office_delivery_date': off_delv_dt,
                'shop_delivery_date': shop_delv_date,
                'customer_delivery_date': cust_delv_date,
                'expected_delivery_date': exp_delv_dt,
                'advance_date': adv_dt,

                'order_request_type': str(r.get('order_request_type') or '').strip(),
                'order_item_type': str(r.get('order_item_type') or r.get('ornament_type') or r.get('ornament') or r.get('article') or '').strip(),
                'order_status': order_stat,
                'state': str(r.get('state') or '').strip(),
                'business_head_name': str(r.get('business_head_name') or '').strip(),
                'order_ro': str(r.get('order_ro') or '').strip(),
                'branch_type': str(r.get('branch_type') or '').strip(),
                'classification_owner': str(r.get('classification_owner') or '').strip(),
                'make_owner': str(r.get('make_owner') or '').strip(),
                'collection_owner': str(r.get('collection_owner') or '').strip(),
                'shop_manger': str(r.get('shop_manger') or '').strip(),
                'request_no': str(r.get('request_no') or '').strip(),
                'sooc_no': str(r.get('sooc_no') or '').strip(),
                'division': str(r.get('division') or '').strip(),
                'group_category': str(r.get('group_category') or '').strip(),
                'group_name': str(r.get('group') or '').strip(),
                'section': str(r.get('section') or '').strip(),
                'purity': str(r.get('purity') or '').strip(),
                'gender': str(r.get('gender') or '').strip(),
                'classification': str(r.get('classification') or '').strip(),
                'collection': str(r.get('collection') or '').strip(),
                'weight': decimal_val(r.get('weight')),
                'size': str(r.get('size') or '').strip(),
                'gross_weight': decimal_val(r.get('gross_weight')),
                'stone_weight': decimal_val(r.get('stone_weight')),
                'other_weight': decimal_val(r.get('other_weight')),
                'net_weight': decimal_val(r.get('net_weight')),
                'advance_no': str(r.get('advance_no') or '').strip(),
                'party_name': str(r.get('party_name') or r.get('party') or '').strip(),
                'party_code': str(r.get('party_code') or '').strip(),
                'party_type': str(r.get('party_type') or '').strip(),
                'customer_name': str(r.get('customer_name') or '').strip(),
                'customer_contact_number': str(r.get('customer_contact_number') or '').strip(),
                'customer_order_request_type': str(r.get('customer_order_request_type') or r.get('customer_order_type') or '').strip(),
                'with_reference': w_ref,
                'make': str(r.get('make') or '').strip(),
                'refrerence_make': str(r.get('refrerence_make') or '').strip(),
                'wide_range': str(r.get('wide_range') or '').strip(),

                'report_month': report_month,
                'report_date': report_date,
                'current_stage': curr_stage,
                'order_ageing_days': order_ageing_days,
                'delivery_delay_days': delivery_delay_days,
                'delay_status': delay_status,
                'delay_bucket': delay_bucket,
                'manager_approval_tat': mgr_tat,
                'collection_owner_approval_tat': coll_tat,
                'customer_approval_tat': cust_tat,
                'party_acceptance_tat': party_tat,
                'office_delivery_tat': off_tat,
                'shop_delivery_tat': shop_tat,
                'overall_order_tat': overall_tat,
                'expected_vs_actual_delivery_days': exp_vs_act,
                'days_to_expected_delivery': days_to_exp,
                'delivery_status': delv_stat,
                'with_reference_status': w_ref_stat,
            })

        emit('processing', f'Writing {len(records):,} records to database...', 80)
        chunk_size = 5000
        for start in range(0, len(records), chunk_size):
            db.session.bulk_insert_mappings(
                CustomerOrderFulfilmentSummarySnapshot,
                records[start:start + chunk_size]
            )
        db.session.commit()

        emit('success', f'Sync completed! {len(records):,} records updated.', 100)
        return {'status': 'success', 'count': len(records)}
    except Exception as exc:
        db.session.rollback()
        logger.exception('Customer Order Fulfilment Summary sync failed')
        emit('error', f'Sync failed: {exc}', 0)
        return {'status': 'error', 'message': str(exc)}
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass


def sync_customer_order_approval_pending_task(task_type_override=None, progress_range=(0, 100), is_subtask=False) -> Dict[str, Any]:
    """
    Syncs customer order approval pending records from ext_view.vw_customer_order_approval_pending_details
    into the local customer_order_approval_pending_snapshot table.
    """
    from app.models.customer_order_approval_pending import CustomerOrderApprovalPendingSnapshot

    TASK_TYPE = task_type_override or 'customer_order_approval_pending'
    start_p, end_p = progress_range

    def emit(status, message, p):
        scaled = int(start_p + (p / 100.0) * (end_p - start_p))
        emit_sync_update(status, message, scaled, data_type=TASK_TYPE)

    emit('processing', 'Starting Pending Customer Order Approvals sync...', 5)
    conn = None
    try:
        conn = get_external_db_connection()
        cursor = conn.cursor(cursor_factory=RealDictCursor)
        emit('processing', 'Connecting to external Azure PostgreSQL database...', 15)

        cursor.execute("SET statement_timeout = 0")
        started_at = time.time()
        try:
            query = "SELECT * FROM ext_view.vw_customer_order_approval_pending_details"
            cursor.execute(query)
            rows = cursor.fetchall()
        except Exception as q_err:
            logger.warning(f"Failed query on ext_view, trying public/default schema: {q_err}")
            conn.rollback()
            cursor.execute("SELECT * FROM vw_customer_order_approval_pending_details")
            rows = cursor.fetchall()

        duration = time.time() - started_at
        emit('processing', f'Fetched {len(rows):,} records in {duration:.1f}s. Updating local snapshot...', 55)

        CustomerOrderApprovalPendingSnapshot.__table__.create(db.engine, checkfirst=True)
        db.session.query(CustomerOrderApprovalPendingSnapshot).delete()

        records = []
        for row in rows:
            comp_pcs = row.get('composition_pending_pcs') or 0
            comp_wt = float(row.get('composition_pending_wt') or 0)
            vt_pcs = row.get('verifying_team_approval_pending_pcs') or 0
            vt_wt = float(row.get('verifying_team_approval_pending_wt') or 0)
            est_pcs = row.get('estimation_and_advance_pending_pcs') or 0
            est_wt = float(row.get('estimation_and_advance_pending_wt') or 0)
            mgr_pcs = row.get('manager_approval_pending_pcs') or 0
            mgr_wt = float(row.get('manager_approval_pending_wt') or 0)
            adv_v_pcs = row.get('advance_verification_pending_pcs') or 0
            adv_v_wt = float(row.get('advance_verification_pending_wt') or 0)
            coll_pcs = row.get('collection_owner_approval_pending_pcs') or 0
            coll_wt = float(row.get('collection_owner_approval_pending_wt') or 0)
            cust_pcs = row.get('customer_approval_pending_pcs') or 0
            cust_wt = float(row.get('customer_approval_pending_wt') or 0)
            pty_pcs = row.get('party_order_creation_pending_pcs') or 0
            pty_wt = float(row.get('party_order_creation_pending_wt') or 0)

            tot_pcs = comp_pcs + vt_pcs + est_pcs + mgr_pcs + adv_v_pcs + coll_pcs + cust_pcs + pty_pcs
            tot_wt = comp_wt + vt_wt + est_wt + mgr_wt + adv_v_wt + coll_wt + cust_wt + pty_wt

            records.append({
                'state': row.get('state'),
                'location': row.get('location'),
                'business_head_name': row.get('business_head_name'),
                'classification_owner': row.get('classification_owner'),
                'classification_owner_emp_code': row.get('classification_owner_emp_code'),
                'make_owner': row.get('make_owner'),
                'make_owner_emp_code': row.get('make_owner_emp_code'),
                'collection_owner': row.get('collection_owner'),
                'collection_owner_emp_code': row.get('collection_owner_emp_code'),
                'request_no': str(row.get('request_no') or '').strip(),
                'request_date': row.get('request_date'),
                'request_type': row.get('request_type'),
                'order_item_type': row.get('order_item_type'),
                'order_ro': row.get('order_ro'),
                'po_number': row.get('po_number'),
                'po_date': row.get('po_date'),
                'sooc': str(row.get('sooc') or '').strip(),
                'barcode': row.get('barcode'),
                'division': row.get('division'),
                'group_category': row.get('group_category'),
                'group': row.get('group'),
                'classification': row.get('classification'),
                'sub_classification': row.get('sub_classification'),
                'make': row.get('make'),
                'refrerence_make': row.get('refrerence_make'),
                'section': row.get('section'),
                'collection': row.get('collection'),
                'reference_collection': row.get('reference_collection'),
                'purity': str(row.get('purity') or '') if row.get('purity') is not None else None,
                'gender': row.get('gender'),
                'weight': row.get('weight'),
                'size': row.get('size'),
                'gross_weight': row.get('gross_weight'),
                'stone_weight': row.get('stone_weight'),
                'other_weight': row.get('other_weight'),
                'net_weight': row.get('net_weight'),
                'advance_no': row.get('advance_no'),
                'advance_date': row.get('advance_date'),
                'party_name': row.get('party_name'),
                'party_code': row.get('party_code'),
                'party_type': row.get('party_type'),
                'customer_name': row.get('customer_name'),
                'customer_phone_number': row.get('customer_phone_number'),
                'reorder': str(row.get('reorder') or '').strip(),
                'supplier_expected_delivery_date': row.get('supplier_expected_delivery_date'),
                'customer_expected_delivery_date': row.get('customer_expected_delivery_date'),
                'combine_order_status': row.get('combine_order_status'),
                'shop_manger': row.get('shop_manger'),
                'verifying_team': row.get('verifying_team'),
                'verifying_team_emp_code': row.get('verifying_team_emp_code'),
                'composition_pending_pcs': comp_pcs,
                'composition_pending_wt': comp_wt,
                'verifying_team_approval_pending_pcs': vt_pcs,
                'verifying_team_approval_pending_wt': vt_wt,
                'estimation_and_advance_pending_pcs': est_pcs,
                'estimation_and_advance_pending_wt': est_wt,
                'manager_approval_pending_pcs': mgr_pcs,
                'manager_approval_pending_wt': mgr_wt,
                'advance_verification_pending_pcs': adv_v_pcs,
                'advance_verification_pending_wt': adv_v_wt,
                'collection_owner_approval_pending_pcs': coll_pcs,
                'collection_owner_approval_pending_wt': coll_wt,
                'customer_approval_pending_pcs': cust_pcs,
                'customer_approval_pending_wt': cust_wt,
                'party_order_creation_pending_pcs': pty_pcs,
                'party_order_creation_pending_wt': pty_wt,
                'total_pending_pcs': tot_pcs,
                'total_pending_wt': tot_wt,
            })

        emit('processing', f'Writing {len(records):,} records to database...', 80)
        chunk_size = 5000
        for start in range(0, len(records), chunk_size):
            db.session.bulk_insert_mappings(
                CustomerOrderApprovalPendingSnapshot,
                records[start:start + chunk_size]
            )
        db.session.commit()

        emit('success', f'Sync completed! {len(records):,} records updated.', 100)
        return {'status': 'success', 'count': len(records)}
    except Exception as exc:
        db.session.rollback()
        logger.exception('Pending Customer Order Approvals sync failed')
        emit('error', f'Sync failed: {exc}', 0)
        return {'status': 'error', 'message': str(exc)}
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass


def sync_design_variant_supplier_mapping_data_task(
    task_type_override=None,
    progress_range=(0, 100),
    is_subtask=False,
) -> Dict[str, Any]:
    """Sync Design Variant Supplier Mapping snapshot from ext_view.vw_design_variant_supplier_mapping."""
    DATA_TYPE = task_type_override or 'design_variant_supplier_mapping'

    def emit(status, message, progress):
        emit_combined_sync_update(status, message, progress, DATA_TYPE, progress_range, is_subtask)

    def to_int_or_none(val):
        if val is None or val == '':
            return None
        try:
            return int(val)
        except (ValueError, TypeError):
            return None

    def clean_str(val):
        if val is None:
            return None
        s = str(val).strip()
        return s if s != '' else None

    source_buffer = None
    try:
        emit('processing', 'Starting resumable Design Variant Supplier Mapping sync...', 5)
        started_at = time.monotonic()
        today = date.today()
        now = datetime.utcnow()
        loaded = 0
        source_buffer = tempfile.TemporaryFile(mode='w+b')
        emit('processing', 'Fetching mapping batches in separate source transactions...', 20)
        fetched = fetch_mapping_batches(get_external_db_connection, source_buffer, emit)
        logger.info(
            'Design Variant Supplier Mapping: fetched %s rows in %.2f seconds; source connection closed.',
            fetched, time.monotonic() - started_at,
        )
        source_buffer.seek(0)

        DesignVariantSupplierMappingSnapshot.__table__.create(db.engine, checkfirst=True)
        if db.engine.dialect.name == 'postgresql':
            db.session.execute(text("SET LOCAL lock_timeout = '15s'"))
            db.session.execute(text("SET LOCAL statement_timeout = '3min'"))
            db.session.execute(text(
                'LOCK TABLE design_variant_supplier_mapping_snapshots IN SHARE ROW EXCLUSIVE MODE'
            ))

        # Replace the snapshot in one transaction, only after a complete fetch.
        db.session.query(DesignVariantSupplierMappingSnapshot).delete(synchronize_session=False)
        emit('processing', f'Loading {fetched:,} Design Variant Supplier Mapping records...', 50)
        next_progress_log = time.monotonic() + 30
        while loaded < fetched:
            source_rows = pickle.load(source_buffer)
            records = [
                {
                    'make': clean_str(row.get('make')),
                    'collection': clean_str(row.get('collection')),
                    'classification': clean_str(row.get('classification')),
                    'division': clean_str(row.get('division')),
                    'group_name': clean_str(row.get('group')),
                    'section': clean_str(row.get('section')),
                    'purity': clean_str(row.get('purity')),
                    'party': clean_str(row.get('party')),
                    'status': to_int_or_none(row.get('status')),
                    'make_owner': clean_str(row.get('make_owner')),
                    'classification_owner': clean_str(row.get('classification_owner')),
                    'collection_owner': clean_str(row.get('collection_owner')),
                    'average_delivery_days': to_int_or_none(row.get('average_delivery_days')),
                    'design_uid': clean_str(row.get('design_uid')),
                    'design_no': clean_str(row.get('design_no')),
                    'design_name': clean_str(row.get('design_name')),
                    'snapshot_date': today,
                    'updated_at': now,
                }
                for row in source_rows
            ]
            # Include NULLs to keep a consistent INSERT shape across rows.
            db.session.bulk_insert_mappings(
                DesignVariantSupplierMappingSnapshot, records, render_nulls=True,
            )
            loaded += len(records)
            elapsed_at = time.monotonic()
            if elapsed_at >= next_progress_log:
                logger.info('Design Variant Supplier Mapping: loaded %s/%s rows, awaiting commit.', loaded, fetched)
                emit('processing', f'Loaded {loaded:,}/{fetched:,} mapping records...', 50 + int(45 * loaded / fetched))
                next_progress_log = elapsed_at + 30

        db.session.commit()
        if db.engine.dialect.name == 'postgresql':
            # Refresh planner estimates after replacing millions of rows.
            try:
                with db.engine.begin() as maintenance:
                    maintenance.execute(text("SET LOCAL lock_timeout = '5s'"))
                    maintenance.execute(text('ANALYZE design_variant_supplier_mapping_snapshots'))
            except Exception:
                logger.warning('Mapping snapshot committed, but planner statistics refresh failed', exc_info=True)
        # The snapshot is already durable. Cache failure must not report the
        # completed data load as failed or trigger another full source fetch.
        cache_warning = None
        try:
            clear_report_cache(redis_client)
        except Exception:
            cache_warning = 'Report cache could not be cleared; the snapshot is saved.'
            logger.warning('Design Variant Supplier Mapping committed, but cache clearing failed', exc_info=True)
        logger.info(
            'Synced %s Design Variant Supplier Mapping rows in %.2f seconds.',
            loaded,
            time.monotonic() - started_at,
        )
        message = f'Sync completed! {loaded:,} records updated.'
        result = {'status': 'success', 'count': loaded}
        if cache_warning:
            message += f' {cache_warning}'
            result['warning'] = cache_warning
        emit('success', message, 100)
        return result
    except Exception as exc:
        db.session.rollback()
        logger.exception('Design Variant Supplier Mapping sync failed')
        message = f'Sync failed: {exc}'
        emit('error', message, 0)
        return {'status': 'error', 'message': message}
    finally:
        if source_buffer is not None:
            source_buffer.close()

