import unittest
from unittest.mock import patch
from flask import Flask, session
from app.extensions import db
from app.models.snapshots import PendingOrderDetailsSnapshot, BranchAuthoritySnapshot
from app.dashboard.routes.location_make_pending_order_summary import (
    build_filter_query, apply_visibility_filter, get_state_filter_options,
    get_location_make_pending_order_summary_leaf_detail,
)


class LocationMakePendingOrderTypeFilterTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.config.update(TESTING=True, SQLALCHEMY_DATABASE_URI='sqlite:///:memory:', SECRET_KEY='test-key')
        db.init_app(self.app)
        self.ctx = self.app.app_context()
        self.ctx.push()
        PendingOrderDetailsSnapshot.__table__.create(db.engine)
        BranchAuthoritySnapshot.__table__.create(db.engine)

        db.session.add_all([
            PendingOrderDetailsSnapshot(id=1, supplier='AACHAL JEWELLERS', location='MUMBAI', make='MAKE_A', order_type='STOCK'),
            PendingOrderDetailsSnapshot(id=2, supplier='AACHAL JEWELLERS', location='DELHI', make='MAKE_B', order_type='CUSTOM'),
            PendingOrderDetailsSnapshot(id=3, supplier='AACHAL JEWELLERS', location='CHENNAI', make='MAKE_C', order_type='REPAIR'),
        ])
        db.session.commit()

    def test_state_filter_and_options_respect_visibility(self):
        first = db.session.get(PendingOrderDetailsSnapshot, 1)
        first.state_id, first.state_name, first.bh_emp_code = '27', 'Maharashtra', '123'
        second = db.session.get(PendingOrderDetailsSnapshot, 2)
        second.state_id, second.state_name, second.bh_emp_code = '7', 'Delhi', '456'
        db.session.commit()
        with self.app.test_request_context('/?state_id=27,%207'):
            session['roles'] = ['ADMIN']
            self.assertEqual([r.id for r in build_filter_query(PendingOrderDetailsSnapshot.query)], [1, 2])
        with self.app.test_request_context('/?state_id=27'):
            session['roles'] = ['ADMIN']
            self.assertEqual([r.id for r in build_filter_query(PendingOrderDetailsSnapshot.query)], [1])
            self.assertEqual(get_state_filter_options(), [
                {'id': '7', 'name': 'Delhi'}, {'id': '27', 'name': 'Maharashtra'}])
            session['roles'] = ['BUSINESS_HEAD']
            session['user_id'] = '456'
            self.assertEqual(build_filter_query(PendingOrderDetailsSnapshot.query).count(), 0)
            self.assertEqual(get_state_filter_options(), [{'id': '7', 'name': 'Delhi'}])

    def test_state_filter_all_unknown_and_combined_filters(self):
        first = db.session.get(PendingOrderDetailsSnapshot, 1)
        first.state_id, first.state_name = '27', 'Maharashtra'
        db.session.commit()
        for params, ids in [('', [1, 2, 3]), ('state_id=27', [1]),
                            ('state_id=missing', []), ('state_id=27&order_type=CUSTOM', [])]:
            with self.subTest(params=params), self.app.test_request_context('/?' + params):
                session['roles'] = ['ADMIN']
                self.assertEqual([r.id for r in build_filter_query(PendingOrderDetailsSnapshot.query)], ids)

    def tearDown(self):
        db.session.remove()
        db.engine.dispose()
        self.ctx.pop()

    def test_single_order_type_filter(self):
        with self.app.test_request_context('/?order_type=STOCK'):
            session['roles'] = ['ADMIN']
            q = build_filter_query(db.session.query(PendingOrderDetailsSnapshot))
            results = q.all()
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0].order_type, 'STOCK')

    def test_showroom_manager_branch_scope_and_supplier_mask(self):
        db.session.get(PendingOrderDetailsSnapshot, 1).branch_id = 10
        db.session.get(PendingOrderDetailsSnapshot, 2).branch_id = 20
        db.session.add(BranchAuthoritySnapshot(branch_id=10, emp_code=123))
        db.session.commit()
        with self.app.test_request_context('/'):
            session['roles'] = ['SHOWROOM_MANAGER']
            session['user_id'] = '123'
            for scope in (apply_visibility_filter, build_filter_query):
                self.assertEqual([r.id for r in scope(PendingOrderDetailsSnapshot.query)], [1])
            with patch('app.dashboard.routes.location_make_pending_order_summary.render_template') as render:
                get_location_make_pending_order_summary_leaf_detail.__wrapped__()
                summaries = render.call_args.kwargs['supplier_summaries']
                self.assertEqual(len(summaries), 1)
                self.assertEqual(summaries[0]['supplier'], 'XXX')
            for emp_code in (None, 'invalid', '456'):
                session['user_id'] = emp_code
                self.assertEqual(build_filter_query(PendingOrderDetailsSnapshot.query).count(), 0)
            session['roles'] = ['SHOWROOM_MANAGER', 'ADMIN']
            self.assertEqual(build_filter_query(PendingOrderDetailsSnapshot.query).count(), 3)

    def test_business_head_dropdown_filter_respects_visibility(self):
        first = db.session.get(PendingOrderDetailsSnapshot, 1)
        first.business_head_name = 'Head A'
        first.bh_emp_code = '123'
        second = db.session.get(PendingOrderDetailsSnapshot, 2)
        second.business_head_name = 'Head B'
        second.bh_emp_code = '456'
        db.session.commit()
        with self.app.test_request_context('/?business_head=Head%20B'):
            session['roles'] = ['ADMIN']
            self.assertEqual([r.id for r in build_filter_query(PendingOrderDetailsSnapshot.query)], [2])
            session['roles'] = ['BUSINESS_HEAD']
            session['user_id'] = '123'
            self.assertEqual(build_filter_query(PendingOrderDetailsSnapshot.query).count(), 0)

    def test_multi_select_order_type_filter(self):
        with self.app.test_request_context('/?order_type=STOCK,REPAIR'):
            session['roles'] = ['ADMIN']
            q = build_filter_query(db.session.query(PendingOrderDetailsSnapshot))
            results = q.all()
            self.assertEqual(len(results), 2)
            types = sorted([r.order_type for r in results])
            self.assertEqual(types, ['REPAIR', 'STOCK'])

    def test_multi_select_order_type_filter_with_whitespace(self):
        with self.app.test_request_context('/?order_type=STOCK%2C%20REPAIR'):
            session['roles'] = ['ADMIN']
            q = build_filter_query(db.session.query(PendingOrderDetailsSnapshot))
            results = q.all()
            self.assertEqual(len(results), 2)
            types = sorted([r.order_type for r in results])
            self.assertEqual(types, ['REPAIR', 'STOCK'])

    def test_empty_order_type_filter(self):
        with self.app.test_request_context('/?order_type='):
            session['roles'] = ['ADMIN']
            q = build_filter_query(db.session.query(PendingOrderDetailsSnapshot))
            results = q.all()
            self.assertEqual(len(results), 3)

    def test_business_head_scope_applies_to_data_and_options(self):
        db.session.get(PendingOrderDetailsSnapshot, 1).bh_emp_code = ' 123 '
        db.session.get(PendingOrderDetailsSnapshot, 2).bh_emp_code = '456'
        db.session.commit()
        with self.app.test_request_context('/'):
            session['roles'] = ['BUSINESS_HEAD']
            session['user_id'] = '123'
            for scope in (build_filter_query, apply_visibility_filter):
                rows = scope(db.session.query(PendingOrderDetailsSnapshot)).all()
                self.assertEqual([r.id for r in rows], [1])

    def test_business_head_without_identity_or_match_sees_no_data(self):
        with self.app.test_request_context('/'):
            session['roles'] = ['BUSINESS_HEAD']
            for user_id in (None, 'unmapped'):
                session['user_id'] = user_id
                self.assertEqual(build_filter_query(PendingOrderDetailsSnapshot.query).count(), 0)

    def test_privileged_roles_bypass_business_head_scope(self):
        with self.app.test_request_context('/'):
            session['user_id'] = '123'
            for role in ('ADMIN', 'MANAGER_2', 'MANAGER-BIC', 'TSK_DIRECTOR', 'EXECUTIVE_DIRECTOR'):
                session['roles'] = ['BUSINESS_HEAD', role]
                self.assertEqual(build_filter_query(PendingOrderDetailsSnapshot.query).count(), 3)

    def test_executive_director_matches_manager_scope_and_leaf_access(self):
        for role in ('MANAGER_2','EXECUTIVE_DIRECTOR','executive_director'):
            with self.subTest(role=role),self.app.test_request_context('/'):
                session['roles']=[role];session['user_id']='unmapped'
                for scope in (apply_visibility_filter,build_filter_query):
                    self.assertEqual(scope(PendingOrderDetailsSnapshot.query).count(),3)
                with patch('app.dashboard.routes.location_make_pending_order_summary.render_template') as render:
                    get_location_make_pending_order_summary_leaf_detail.__wrapped__()
                    summaries=render.call_args.kwargs['supplier_summaries']
                    self.assertEqual(sum(len(row['details']) for row in summaries),3)
                    self.assertTrue(all(row['supplier']=='AACHAL JEWELLERS' for row in summaries))
            with self.app.test_request_context('/?order_type=CUSTOM'):
                session['roles']=[role]
                rows=build_filter_query(PendingOrderDetailsSnapshot.query).all()
                self.assertEqual([row.id for row in rows],[2])

    def test_modal_supplier_names_masked_for_business_head(self):
        with self.app.test_request_context('/'):
            session['roles'] = ['ADMIN', 'BUSINESS_HEAD']
            with patch('app.dashboard.routes.location_make_pending_order_summary.render_template') as render:
                get_location_make_pending_order_summary_leaf_detail.__wrapped__()
                summaries = render.call_args.kwargs['supplier_summaries']
                self.assertTrue(summaries)
                self.assertTrue(all(row['supplier'] == 'XXX' for row in summaries))
            session['roles'] = ['ADMIN']
            with patch('app.dashboard.routes.location_make_pending_order_summary.render_template') as render:
                get_location_make_pending_order_summary_leaf_detail.__wrapped__()
                self.assertEqual(render.call_args.kwargs['supplier_summaries'][0]['supplier'], 'AACHAL JEWELLERS')

    def test_business_head_cannot_probe_supplier_names(self):
        with self.app.test_request_context('/?supplier=NONEXISTENT'):
            session['roles'] = ['ADMIN', 'BUSINESS_HEAD']
            self.assertEqual(build_filter_query(PendingOrderDetailsSnapshot.query).count(), 3)
        with self.app.test_request_context('/?search=AACHAL'):
            session['roles'] = ['ADMIN', 'BUSINESS_HEAD']
            self.assertEqual(build_filter_query(PendingOrderDetailsSnapshot.query).count(), 0)
