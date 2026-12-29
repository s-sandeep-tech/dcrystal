import os
import sys

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app
from app.extensions import db
from app.models.rbac import Menu, Role, Permission
from app.utils.rbac_cache import increment_rbac_version


def add_menu():
    app = create_app()
    with app.app_context():
        title = "Sales & Stock Composition Analysis for Purchase Plan"
        url = "/sales-stock-composition-analysis-for-purchase-plan"
        sort_order = 16004

        menu = Menu.query.filter_by(url=url).first()
        if not menu:
            menu = Menu(title=title, url=url, icon="pie_chart", sort_order=sort_order,
                        permission_required="dashboard.view")
            db.session.add(menu)

        role = Role.query.filter_by(name="BUSINESS_HEAD").one_or_none()
        if not role:
            role = Role(name="BUSINESS_HEAD")
            db.session.add(role)
        if menu not in role.menus:
            role.menus.append(menu)
        if menu.permission_required == "dashboard.view":
            permission = Permission.query.filter_by(name="dashboard.view").one()
            if permission not in role.permissions:
                role.permissions.append(permission)
        db.session.commit()
        increment_rbac_version()
        print(f"BUSINESS_HEAD menu configured: {title}")


if __name__ == "__main__":
    add_menu()
