"""Isolated browser fixture. No database, authentication or external connections."""
from pathlib import Path
import sys

from flask import Flask, jsonify, render_template, request
from jinja2 import ChoiceLoader, DictLoader

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_purchase_recommendation import sales_row, stock_row
from app.services import purchase_recommendation as report
from app.services import sales_xyz_drilldown as abc

app_dir = Path(__file__).resolve().parents[2] / 'app'
app = Flask(__name__, template_folder=str(app_dir / 'templates'), static_folder=str(app_dir / 'static'))
app.jinja_loader = ChoiceLoader([DictLoader({'base.html': '''<!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1"><style>html,body{height:100%;margin:0}body{display:flex;flex-direction:column}button,input,select{box-sizing:border-box}</style>{% block extra_head %}{% endblock %}</head><body>{% block content %}{% endblock %}{% block sidebar %}{% endblock %}{% block extra_scripts %}{% endblock %}</body></html>'''}), app.jinja_loader])


@app.get('/purchase-recommendation', endpoint='dashboard.purchase_recommendation_page')
def page():
    start, end = abc.defaults()
    return render_template('purchase_recommendation.html', start=start, end=end)


@app.get('/api/purchase-recommendation', endpoint='dashboard.purchase_recommendation_data')
def data():
    filters, settings, parent = report.parse_request(request.args)
    branch_row, branch_page = report.parse_branch_page(request.args, filters, parent)
    a = sales_row(filters)
    b = sales_row(filters, product='2', pieces=5, weight=40)
    c = sales_row(filters, branch='2', pieces=90, weight=720)
    d = sales_row(filters, branch='2', product='2', pieces=5, weight=40)
    sales = [a, b, c, d]
    stock = [stock_row(a), stock_row(b, 0, 0), stock_row(c, 0, 0), stock_row(d, 0, 0)]
    if request.args.get('fixture_unmatched') == '1':
        index = next(i for i, dim in enumerate(report.dimensions(filters)) if dim[0] == 'type_id')
        stock[0][f'd{index}'] = '2'
        stock[0][f'l{index}'] = 'Different current stock type'
    if request.args.get('fixture_many') == '1':
        sales = [sales_row(filters, branch=str(i)) for i in range(1, 62)]
        stock = [stock_row(row) for row in sales]
    if 'branch_id' in filters['selections']:
        sales = [r for r in sales if r['branch_id'] in filters['selections']['branch_id']]
        stock = [r for r in stock if r['branch_id'] in filters['selections']['branch_id']]
    elif 'branch_id' in filters['all_selections']:
        sales = [r for r in sales if r['branch_id'] not in filters['all_selections']['branch_id']]
        stock = [r for r in stock if r['branch_id'] not in filters['all_selections']['branch_id']]
    return jsonify(data=report.build_report(sales, stock, filters, settings, parent,
                                            '2026-12-01T10:00:00', branch_row=branch_row, branch_page=branch_page))


@app.get('/api/purchase-recommendation/branches')
def branches():
    return jsonify(data={'options': [{'value': '1', 'label': 'Shop 1'}, {'value': '2', 'label': 'Shop 2'}], 'warning': None})


@app.get('/sales-xyz-drilldown')
def abc_page():
    start, end = abc.defaults()
    return render_template('sales_xyz_drilldown.html', start=start, end=end,
                           levels=abc.HIERARCHIES['default'], hierarchies=abc.HIERARCHIES,
                           filter_fields=abc.FILTERS, excluded_makes=abc.EXCLUDED_MAKES,
                           excluded_sections=abc.EXCLUDED_SECTIONS, default_branch_types=abc.DEFAULT_BRANCH_TYPES)


@app.get('/api/sales-xyz-drilldown/<segment>', endpoint='dashboard.sales_xyz_drilldown_segment')
def abc_data(segment):
    if segment == 'options':
        return jsonify(data=[])
    filters, settings, parent = report.parse_request(request.args)
    s = sales_row(filters)
    result = report.build_report([s], [stock_row(s)], filters, settings, parent)
    for row in result['rows']:
        row['contributions'] = dict.fromkeys(('pieces', 'weight', 'turnover', 'profit'), 100)
    return jsonify(data={'rows': result['rows'], 'totals': {'pieces': 180, 'weight': 1.44, 'turnover': 100, 'profit': 10},
                         'level': result['level'], 'leaf': result['leaf']})


if __name__ == '__main__':
    import logging
    logging.getLogger('werkzeug').setLevel(logging.ERROR)
    app.run(host='127.0.0.1', port=int(sys.argv[1]), use_reloader=False)
