"""Register the read-only report. Other roles also need both source report grants."""
from app import create_app
from app.extensions import db
from app.models.rbac import Menu, Role, RoleMenu
from app.utils.rbac_cache import increment_rbac_version


def seed_menu():
    menu = Menu.query.filter_by(url='/purchase-recommendation').first()
    if menu is None:
        sibling = Menu.query.filter_by(url='/sales-stock-composition-analysis-for-purchase-plan').first()
        menu = Menu(title='Purchase Recommendation', url='/purchase-recommendation',
                    icon='shopping_cart', sort_order=85, parent_id=sibling.parent_id if sibling else None)
        db.session.add(menu)
        db.session.flush()
    admin = Role.query.filter_by(name='ADMIN').first()
    if admin and not db.session.get(RoleMenu, (admin.id, menu.id)):
        db.session.add(RoleMenu(role_id=admin.id, menu_id=menu.id))
    db.session.commit()
    increment_rbac_version()


if __name__ == '__main__':
    with create_app().app_context():
        seed_menu()
