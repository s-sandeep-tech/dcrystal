from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch
from uuid import UUID

from flask import Flask
from jinja2 import Environment, FileSystemLoader, select_autoescape

from app.dashboard.routes import design_variant_supplier_mapping as report
from app.extensions import db
from app.utils.design_images import lookup_design_image_urls


def uid(number):
    return str(UUID(int=number))


class SupplierDesignGalleryTests(TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.config.update(SQLALCHEMY_DATABASE_URI='sqlite://', SQLALCHEMY_TRACK_MODIFICATIONS=False)
        db.init_app(self.app)
        self.context = self.app.app_context()
        self.context.push()
        self.addCleanup(self.context.pop)
        self.addCleanup(db.session.remove)
        self.model = report.DesignVariantSupplierMappingSnapshot
        self.model.__table__.create(db.engine)

    def add(self, number, **kwargs):
        values = dict(design_uid=uid(number), design_no=f'D-{number}', design_name=f'Design {number}',
                      party="AACHAL'S", collection='Heritage', section='Bangles', make='Gold', status=100)
        values.update(kwargs)
        db.session.add(self.model(**values))

    def lookup(self, params=''):
        db.session.commit()
        with self.app.test_request_context('/api/design-variant-supplier-mapping/design-images?' + params), patch.object(
            report, 'lookup_design_image_urls', side_effect=lambda ids, connect: {key: '/image/' + key for key in ids}
        ) as images:
            response = report.get_design_variant_supplier_mapping_images.__wrapped__()
        return response, images

    def test_distinct_designs_respect_filters_and_clicked_section(self):
        self.add(1)
        self.add(1)  # Multiple supplier/variant mappings must yield one gallery item.
        self.add(2, section='Chains')
        self.add(3, make='Silver')
        self.add(4, status=-10)
        self.add(5, party='Another party')
        response, images = self.lookup("make=Gold&scope_level=section&scope_party=AACHAL%27S&scope_collection=Heritage&scope_section=Bangles")
        self.assertEqual(response.json['total'], 1)
        self.assertEqual([r['design_uid'] for r in response.json['designs']], [uid(1)])
        self.assertEqual(response.json['designs'][0]['image_url'], '/image/' + uid(1))
        images.assert_called_once_with([uid(1)], report.get_external_db_connection)
        self.assertEqual(response.headers['Cache-Control'], 'no-store')

    def test_pagination_uses_unique_designs_and_keeps_page_bounded(self):
        for number in range(1, 26):
            self.add(number)
        self.add(1)
        response, images = self.lookup('page=2')
        self.assertEqual(response.json['total'], 25)
        self.assertEqual(response.json['per_page'], 24)
        self.assertTrue(response.json['has_prev'])
        self.assertFalse(response.json['has_next'])
        self.assertEqual([r['design_uid'] for r in response.json['designs']], [uid(25)])
        self.assertEqual(len(images.call_args.args[0]), 1)

    def test_unknown_scope_matches_null_and_empty_values(self):
        self.add(1, party=None)
        self.add(2, party='')
        self.add(3)
        response, _ = self.lookup('scope_level=party&scope_party=Unknown')
        self.assertEqual(response.json['total'], 2)

    def test_search_and_owner_filters_match_the_report(self):
        self.add(1, collection_owner='Owner A', design_name='Rose')
        self.add(2, collection_owner='Owner B', design_name='Rose')
        self.add(3, collection_owner='Owner A', design_name='Lotus')
        response, _ = self.lookup('collection_owner=Owner+A&search=Rose')
        self.assertEqual([r['design_uid'] for r in response.json['designs']], [uid(1)])

    def test_invalid_or_incomplete_scope_is_rejected(self):
        for params in ['scope_level=invalid', 'scope_level=section&scope_party=A']:
            response, images = self.lookup(params)
            self.assertEqual(response[1], 400)
            images.assert_not_called()

    def test_status_galleries_match_status_and_row_filters_without_duplicates(self):
        self.add(1, status=100)
        self.add(1, status=100)
        self.add(1, status=0)  # One design can legitimately appear in two statuses.
        self.add(2, status=90)
        self.add(3, status=None)
        self.add(4, status=0, party='Other party')
        self.add(5, status=100, make='Silver')
        self.add(6, status=-10)
        for status, expected in [('accepted', [uid(1)]), ('pending', [uid(1)]), ('rejected', [uid(2)])]:
            response, _ = self.lookup(f"make=Gold&scope_level=party&scope_party=AACHAL%27S&design_status={status}")
            self.assertEqual([r['design_uid'] for r in response.json['designs']], expected)
            self.assertEqual(response.json['total'], 1)
        response, _ = self.lookup("make=Gold&scope_level=party&scope_party=AACHAL%27S")
        self.assertEqual(response.json['total'], 3)

    def test_status_gallery_pagination_does_not_mix_other_statuses(self):
        for number in range(1, 51):
            self.add(number, status=100 if number <= 25 else 90)
        response, _ = self.lookup('design_status=accepted&page=2')
        self.assertEqual([r['design_uid'] for r in response.json['designs']], [uid(25)])
        self.assertEqual(response.json['total'], 25)
        self.assertFalse(response.json['has_next'])

    def test_invalid_status_does_not_fetch_attachments(self):
        response, images = self.lookup('design_status=invalid')
        self.assertEqual(response[1], 400)
        images.assert_not_called()

    def test_gallery_cache_is_separate_for_each_status(self):
        self.add(1)
        self.add(2, status=0)
        with patch.object(report, 'cached_mapping_value', side_effect=lambda namespace, key, build, **kwargs: build()) as cached:
            self.lookup('design_status=accepted')
            self.lookup('design_status=pending')
        keys = [call.args[1] for call in cached.call_args_list]
        self.assertNotEqual(keys[0], keys[1])
        self.assertEqual((keys[0][3], keys[1][3]), ('accepted', 'pending'))

    def test_source_failure_returns_retryable_message_without_private_details(self):
        self.add(1)
        db.session.commit()
        with self.app.test_request_context('/'), patch.object(
            report, 'lookup_design_image_urls', side_effect=RuntimeError('private connection details')
        ), patch.object(report.logger, 'exception'):
            response, status = report.get_design_variant_supplier_mapping_images.__wrapped__()
        self.assertEqual(status, 503)
        self.assertNotIn('private', response.get_data(as_text=True))

    def test_api_requires_authentication(self):
        with self.app.test_request_context('/api/design-variant-supplier-mapping/design-images'), patch.object(
            report, 'lookup_design_image_urls'
        ) as images:
            _, status = report.get_design_variant_supplier_mapping_images()
        self.assertEqual(status, 401)
        images.assert_not_called()

    def test_api_requires_supplier_report_access(self):
        actor = SimpleNamespace(is_active=True, username='viewer', is_admin=False,
                                roles=[SimpleNamespace(name='VIEWER', permissions=[], menus=[])])
        with self.app.test_request_context('/api/design-variant-supplier-mapping/design-images'), patch(
            'app.utils.decorators.verify_jwt_in_request'
        ), patch('app.utils.decorators.get_jwt_identity', return_value='1'), patch.object(
            db.session, 'get', return_value=actor
        ), patch.object(report, 'lookup_design_image_urls') as images:
            _, status = report.get_design_variant_supplier_mapping_images()
        self.assertEqual(status, 403)
        images.assert_not_called()

    def test_granted_report_viewer_can_open_gallery(self):
        self.add(1)
        db.session.commit()
        menu = SimpleNamespace(url='/design-variant-supplier-mapping', permission_required=None)
        actor = SimpleNamespace(is_active=True, username='viewer', is_admin=False,
                                roles=[SimpleNamespace(name='VIEWER', permissions=[], menus=[menu])])
        with self.app.test_request_context('/api/design-variant-supplier-mapping/design-images'), patch(
            'app.utils.decorators.verify_jwt_in_request'
        ), patch('app.utils.decorators.get_jwt_identity', return_value='1'), patch.object(
            db.session, 'get', return_value=actor
        ), patch.object(report, 'lookup_design_image_urls', return_value={}):
            response = report.get_design_variant_supplier_mapping_images()
        self.assertEqual(response.json['total'], 1)
        self.assertIsNone(response.json['designs'][0]['image_url'])

    def test_count_buttons_escape_scope_attributes(self):
        templates = Path(report.__file__).resolve().parents[2] / 'templates'
        env = Environment(loader=FileSystemLoader(templates), autoescape=select_autoescape())
        row = dict(level='section', party='A"<B', collection='Heritage', section='Bangles',
                   total_designs=2, accepted_designs=2, pending_designs=0, rejected_designs=0, avg_delivery_days=12)
        html = env.get_template('partials/_design_variant_supplier_mapping_table.html').render(rows=[row], is_child_rows=True)
        self.assertIn('data-design-gallery', html)
        self.assertIn('data-scope-party="A&#34;&lt;B"', html)
        self.assertIn('data-scope-level="section"', html)


class BatchAttachmentTests(TestCase):
    def test_one_parameterized_view_lookup_normalizes_urls_and_groups_uids(self):
        conn = MagicMock()
        cursor = conn.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value = [
            (UUID(int=1), 'javascript:alert(1)'), (UUID(int=1), '/attachments/one.jpg'),
            (UUID(int=2), 'https://images.example/two.jpg'),
        ]
        connect = MagicMock(return_value=conn)
        images = lookup_design_image_urls([uid(1), uid(2)], connect)
        self.assertEqual(images, {uid(1): 'https://crystal.kalyanjewellers.company/attachments/one.jpg',
                                  uid(2): 'https://images.example/two.jpg'})
        query, values = cursor.execute.call_args.args
        self.assertIn('FROM ext_view.vw_design_attachment', query)
        self.assertIn('WHERE design_uid IN (%s, %s)', query)
        self.assertEqual(values, (uid(1), uid(2)))
        self.assertNotIn(uid(1), query)
        conn.set_session.assert_called_once_with(readonly=True)
        conn.close.assert_called_once()

    def test_empty_page_does_not_connect(self):
        connect = MagicMock()
        self.assertEqual(lookup_design_image_urls([], connect), {})
        connect.assert_not_called()

    def test_failure_closes_source_connection(self):
        conn = MagicMock()
        conn.cursor.return_value.__enter__.return_value.execute.side_effect = RuntimeError('disconnected')
        with self.assertRaises(RuntimeError):
            lookup_design_image_urls([uid(1)], lambda: conn)
        conn.close.assert_called_once()
