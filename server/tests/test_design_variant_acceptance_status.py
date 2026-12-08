import re
import unittest
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape


class AcceptanceStatusTests(unittest.TestCase):
    def setUp(self):
        templates = Path(__file__).resolve().parents[1] / 'app/templates'
        self.env = Environment(loader=FileSystemLoader(templates), autoescape=select_autoescape())
        self.macro = self.env.get_template('partials/_design_variant_acceptance_status.html').module.acceptance_status

    def widths(self, html):
        return [float(width) for width in re.findall(r'style="width: ([\d.]+)%"', html)]

    def test_one_bar_has_three_values_and_retains_unallocated_track(self):
        html = str(self.macro(100, 65, 25, 5))
        self.assertEqual(html.count('class="dv-acceptance-bar"'), 1)
        self.assertIn('65.0%', html)
        self.assertIn('25.0%', html)
        self.assertIn('Rejected <strong>5.0%</strong>', html)
        self.assertEqual(self.widths(html), [65, 25, 5])
        self.assertIn('data-normalized="false"', html)

    def test_overlapping_statuses_fit_bar_without_changing_percentages(self):
        html = str(self.macro(100, 80, 60, 20))
        self.assertIn('80.0%', html)
        self.assertIn('60.0%', html)
        self.assertIn('Rejected <strong>20.0%</strong>', html)
        green, red, grey = self.widths(html)
        self.assertAlmostEqual(green, 100 * 80 / 160, places=4)
        self.assertAlmostEqual(green + red + grey, 100, places=4)
        self.assertIn('data-normalized="true"', html)
        self.assertIn('bar segments are scaled to fit', html)

    def test_zero_total_has_zero_values_and_no_colored_width(self):
        html = str(self.macro(0, 0, 0))
        self.assertIn('Accepted <strong>0.0%</strong>', html)
        self.assertIn('Pending <strong>0.0%</strong>', html)
        self.assertEqual(self.widths(html), [0, 0])
        self.assertNotIn('Rejected', html)
        self.assertNotIn('dv-acceptance-segment-rejected', html)

    def test_zero_rejected_hides_label_and_segment_without_changing_other_values(self):
        html = str(self.macro(100, 65, 25, 0))
        self.assertNotIn('Rejected', html)
        self.assertNotIn('dv-acceptance-rejected', html)
        self.assertNotIn('dv-acceptance-segment-rejected', html)
        self.assertEqual(self.widths(html), [65, 25])
        self.assertIn('Accepted 65.0%, Pending acceptance 25.0%.', html)

    def test_exact_hundred_percent_is_not_marked_as_overlapping(self):
        html = str(self.macro(7, 2, 5))
        self.assertIn('data-normalized="false"', html)
        self.assertIn('28.6%', html)
        self.assertIn('71.4%', html)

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
        self.assertEqual(html.count('class="dv-acceptance-bar"'), 4)
        self.assertLess(html.index('data-sort-key="accepted_pct"'), html.index('data-sort-key="avg_delivery_days"'))
        self.assertIn('Accepted 10.0%, Pending acceptance 20.0%, Rejected 5.0%.', html)
        self.assertIn('Accepted 100.0%, Pending acceptance 0.0%, Rejected 100.0%.', html)
        footer = html.split('<tfoot', 1)[1]
        self.assertIn('Accepted 10.9%, Pending acceptance 19.8%, Rejected 5.0%.', footer)
        self.assertNotIn('55.0%', footer)

    def test_formatted_counts_do_not_break_grand_total_percentages(self):
        html = str(self.macro('1,000', '650', '250', '100'))
        self.assertEqual(self.widths(html), [65, 25, 10])

    def test_rejected_only_designs_fill_grey_segment(self):
        html = str(self.macro(40, 0, 0, 40))
        self.assertIn('Rejected <strong>100.0%</strong>', html)
        self.assertEqual(self.widths(html), [0, 0, 100])
        self.assertIn('data-normalized="false"', html)

    def test_empty_table_spans_all_eight_columns(self):
        html = self.env.get_template('partials/_design_variant_supplier_mapping_table.html').render(
            rows=[], stats=None, is_child_rows=False, current_level='party', pagination=None)
        self.assertIn('colspan="8"', html)
