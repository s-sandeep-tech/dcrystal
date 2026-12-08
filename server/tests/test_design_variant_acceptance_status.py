import re
import unittest
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape


class AcceptanceStatusTests(unittest.TestCase):
    def setUp(self):
        templates = Path(__file__).resolve().parents[1] / 'app/templates'
        self.env = Environment(loader=FileSystemLoader(templates), autoescape=select_autoescape())
        self.macro = self.env.get_template('partials/_design_variant_acceptance_status.html').module.acceptance_status

    def percentages(self, html):
        return [float(value) for value in re.findall(r'<span>([\d.]+)%</span>', html)]

    def test_independent_chips_use_design_denominator(self):
        html = str(self.macro(100, 65, 25, 5))
        self.assertEqual(self.percentages(html), [65, 25, 5])
        self.assertIn('data-percentage-basis="unique-designs"', html)
        self.assertNotIn('dv-acceptance-bar', html)
        self.assertNotIn('style="width:', html)

    def test_overlapping_statuses_are_never_rescaled_into_one_bar(self):
        html = str(self.macro(1, 1, 1, 1))
        self.assertEqual(self.percentages(html), [100, 100, 100])
        self.assertIn('a design can appear in multiple statuses', html)
        self.assertNotIn('normalized', html)
        self.assertNotIn('33.3%', html)

    def test_zero_total_is_safe(self):
        html = str(self.macro(0, 0, 0))
        self.assertEqual(self.percentages(html), [0, 0, 0])
        self.assertEqual(html.count(' dv-status-zero'), 3)

    def test_zero_rejected_keeps_consistent_chip_positions(self):
        html = str(self.macro(100, 65, 25, 0))
        self.assertEqual(self.percentages(html), [65, 25, 0])
        self.assertIn('dv-status-rejected dv-status-zero', html)
        self.assertIn('Pending acceptance: 25.0% of unique designs', html)

    def test_non_overlapping_counts_and_rounding(self):
        self.assertEqual(self.percentages(str(self.macro(7, 2, 5))), [28.6, 71.4, 0])

    def test_every_hierarchy_and_grand_total_use_their_own_counts(self):
        rows = [dict(level=level, party='Party', collection='Collection', section='Section',
                     total_designs=total, accepted_designs=accepted, pending_designs=pending,
                     rejected_designs=rejected, avg_delivery_days=12)
                for level, total, accepted, pending, rejected in [('party', 100, 10, 20, 5),
                    ('collection', 1, 1, 0, 1), ('section', 0, 0, 0, 0)]]
        stats = dict(total_designs='101', total_designs_raw=101, accepted_designs='11',
                     pending_designs='20', rejected_designs='5', avg_delivery_days='12.0')
        html = self.env.get_template('partials/_design_variant_supplier_mapping_table.html').render(
            rows=rows, stats=stats, is_child_rows=False, current_level='party', pagination=None)
        self.assertEqual(html.count('class="dv-acceptance-status"'), 4)
        self.assertLess(html.index('data-sort-key="accepted_pct"'), html.index('data-sort-key="avg_delivery_days"'))
        self.assertIn('Accepted 10.0%, Pending acceptance 20.0%, Rejected 5.0%.', html)
        self.assertIn('Accepted 100.0%, Pending acceptance 0.0%, Rejected 100.0%.', html)
        footer = html.split('<tfoot', 1)[1]
        self.assertIn('Accepted 10.9%, Pending acceptance 19.8%, Rejected 5.0%.', footer)
        self.assertIn('data-design-gallery', html)
        self.assertIn('sticky-footer', html)

    def test_formatted_grand_total_counts(self):
        self.assertEqual(self.percentages(str(self.macro('1,000', '650', '250', '100'))), [65, 25, 10])

    def test_rejected_only_designs_use_rejected_chip(self):
        html = str(self.macro(40, 0, 0, 40))
        self.assertEqual(self.percentages(html), [0, 0, 100])
        self.assertIn('Rejected: 100.0%', html)

    def test_empty_table_spans_all_eight_columns(self):
        html = self.env.get_template('partials/_design_variant_supplier_mapping_table.html').render(
            rows=[], stats=None, is_child_rows=False, current_level='party', pagination=None)
        self.assertIn('colspan="8"', html)
