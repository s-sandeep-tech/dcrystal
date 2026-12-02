from flask import Blueprint, current_app, jsonify, render_template, request, session
from flask_jwt_extended import create_access_token, jwt_required, get_jwt_identity, get_jwt
from app.models import User, UserPasswordHistory, LoginAttemptLog, AuditLog
from app.extensions import db, limiter
from datetime import datetime, timedelta
from app.services.auth_service import auth_service
from app.services.email_verification_service import (
    hash_verification_token,
    issue_verification_token,
    send_verification_email,
)
from app.utils.decorators import require_role

import re
from html import escape

auth_bp = Blueprint('auth', __name__)

ALLOWED_EMAIL_DOMAINS = ('kalyanjewellers.tech', 'kalyanjewellers.net', 'kalyanjewellers.net.in', 'kalyanjewellers.store')


def encode_log_text(value):
    return escape(str(value), quote=True) if value is not None else None


def validate_company_email(email):
    """Allow user accounts only for the configured company email domains."""
    normalized_email = (email or '').strip().lower()
    domains = '|'.join(re.escape(domain) for domain in ALLOWED_EMAIL_DOMAINS)
    if not re.fullmatch(r'[^@\s]+@(?:' + domains + ')', normalized_email):
        return False, "Email must use the @kalyanjewellers.tech, @kalyanjewellers.net, @kalyanjewellers.net.in, or @kalyanjewellers.store domain"
    return True, normalized_email

def validate_password_strength(password):
    """
    Minimum 6 characters, at least one uppercase, one lowercase, one number, 
    one special character, and no spaces.
    """
    if len(password) < 6:
        return False, "Password must be at least 6 characters long"
    if ' ' in password:
        return False, "Password cannot contain spaces"
    if not re.search(r"[a-z]", password):
        return False, "Password must contain at least one lowercase letter"
    if not re.search(r"[A-Z]", password):
        return False, "Password must contain at least one uppercase letter"
    if not re.search(r"\d", password):
        return False, "Password must contain at least one numeric digit"
    if not re.search(r"[^a-zA-Z\d\s]", password):
        return False, "Password must contain at least one special character"
    return True, ""

@auth_bp.route('/login', methods=['POST'])
@limiter.limit("10 per minute per IP")
def login():
    data = request.json
    user_id = data.get('user_id')
    password = data.get('password')

    if not user_id or not password:
        return jsonify({"msg": "Missing user id or password"}), 400

    user = User.query.filter_by(user_id=user_id).first()

    # Rate limit per account identifier (custom limit)
    # Note: Flask-Limiter doesn't easily support dynamic identifiers in @limit decorators for complex logic,
    # but we handle it via AuthService lockout.

    if user and auth_service.is_locked_out(user):
        auth_service.log_attempt(user_id, user_id=user.user_id, status='failure', failure_reason='locked_out')
        return jsonify({"msg": "Account is temporarily locked. Please try again later (Apx. 1 Hour)."}), 423

    if user and not user.is_active:
        auth_service.log_attempt(user_id, user_id=user.user_id, status='failure', failure_reason='account_disabled')
        return jsonify({"msg": "This account has been disabled. Please contact your administrator."}), 403

    if user and user.check_password(password):
        # SHOWROOM_MANAGER network restriction check
        from app.utils.access_policy import effective_roles
        user_roles = sorted(effective_roles(user))
        if 'SHOWROOM_MANAGER' in user_roles:
            access_channel = request.headers.get('X-Access-Channel')
            if access_channel != 'private':
                auth_service.log_attempt(user_id, user_id=user.user_id, status='failure', failure_reason='network_restriction')
                return jsonify({"msg": "Access denied. Login attempts from public networks are not permitted. Please connect to the private network and try again."}), 403

        # Store in session for server-side auth checks (e.g. data filtering)
        session['user_id'] = user.user_id
        session['session_version'] = user.session_version
        session['username'] = user.username
        session['is_admin'] = 'ADMIN' in user_roles
        session['roles'] = user_roles
        session['must_reset_password'] = user.must_reset_password
        
        auth_service.handle_successful_login(user, request.remote_addr)
        from app.services.user_preferences import general_preferences
        preferences = general_preferences(user)
        
        access_token = create_access_token(
            identity=str(user.id), 
            expires_delta=timedelta(days=7),
            additional_claims={'session_version': user.session_version}
        )
        
        response = jsonify(
            access_token=access_token, 
            user=user.to_dict(),
            force_reset=user.must_reset_password,
            landing_page=preferences['landing_page']
        )
        # Set cookie for session recovery (standard GET requests)
        response.set_cookie('access_token', access_token, 
                            httponly=True, 
                            max_age=7*24*3600, 
                            samesite='Lax')
        
        return response, 200

    # Handle failure (user exists or not)
    auth_service.handle_failed_login(user, user_id)
    return jsonify({"msg": "Bad user id or password"}), 401

@auth_bp.route('/register', methods=['POST'])
@jwt_required()
@require_role('ADMIN')
def register():
    data = request.json
    user_id = data.get('user_id')
    username = data.get('username')
    password = data.get('password')
    email = data.get('email')

    if not user_id or not username or not password or not email:
        return jsonify({"msg": "Missing required fields"}), 400

    is_valid, email_or_error = validate_company_email(email)
    if not is_valid:
        return jsonify({"msg": email_or_error}), 400
    email = email_or_error

    if User.query.filter_by(user_id=user_id).first():
        return jsonify({"msg": "User ID already exists"}), 400
    if User.query.filter_by(username=username).first():
        return jsonify({"msg": "Username already exists"}), 400
    if User.query.filter_by(email=email).first():
        return jsonify({"msg": "Email already exists"}), 400

    new_user = User(user_id=user_id, username=username, email=email, is_active=False)
    
    is_valid, error_msg = validate_password_strength(password)
    if not is_valid:
        return jsonify({"msg": error_msg}), 400
        
    new_user.set_password(password)
    verification_token = issue_verification_token(new_user)
    db.session.add(new_user)
    db.session.commit()

    email_sent = True
    try:
        send_verification_email(new_user, verification_token)
    except Exception as exc:
        email_sent = False
        current_app.logger.error("Failed to send verification email for user %s: %s", new_user.id, exc)

    return jsonify({
        "msg": "User created. Verification email sent." if email_sent else
               "User created but the verification email could not be sent. Ask an administrator to resend it.",
        "email_sent": email_sent,
    }), 201


@auth_bp.route('/verify-email', methods=['GET'])
@limiter.limit("30 per minute per IP")
def verify_email():
    token = (request.args.get('token') or '').strip()
    if not token:
        return render_template(
            'email_verification_result.html',
            success=False,
            message='The activation link is invalid.',
        ), 400

    user = User.query.filter_by(
        email_verification_token_hash=hash_verification_token(token)
    ).first()
    now = datetime.utcnow()
    if not user:
        return render_template(
            'email_verification_result.html',
            success=False,
            message='The activation link is invalid or has already been used.',
        ), 400

    if not user.email_verification_expires_at or user.email_verification_expires_at < now:
        return render_template(
            'email_verification_result.html',
            success=False,
            message='The activation link has expired. Contact an administrator to resend it.',
        ), 410

    user.email_verified_at = now
    user.email_verification_token_hash = None
    user.email_verification_expires_at = None
    user.is_active = True

    db.session.add(AuditLog(
        user_id=user.id,
        action="EMAIL_VERIFIED",
        target_type="USER",
        target_id=str(user.id),
        details={
            "email": user.email,
            "username": user.username,
            "user_id": user.user_id,
            "ip": request.headers.get('X-Forwarded-For', request.remote_addr),
            "user_agent": request.headers.get('User-Agent'),
            "method": "email_token"
        }
    ))
    db.session.commit()
    current_app.logger.info("User %s (%s) verified email successfully.", user.id, user.username)

    return render_template(
        'email_verification_result.html',
        success=True,
        message='Your email has been verified and your account is now active.',
    )

@auth_bp.route('/me', methods=['GET'])
@jwt_required()
def get_me():
    user_id = get_jwt_identity()
    user = User.query.get(user_id)
    if not user:
        return jsonify({"msg": "User not found"}), 404
    return jsonify(user.to_dict()), 200

from app.utils.rbac_cache import build_menu_tree, get_user_permissions

@auth_bp.route('/me/menus', methods=['GET'])
@jwt_required()
def get_my_menus():
    user_id = get_jwt_identity()
    user = db.session.get(User, int(user_id))
    if not user or not user.is_active:
        return jsonify(msg='Unauthorized'), 401
    from app.utils.report_catalog import personal_sidebar
    menus = build_menu_tree(user_id)
    perms = list(get_user_permissions(user_id))
    response = jsonify(menus=menus, permissions=perms, sidebar_menus=personal_sidebar(user, menus))
    response.headers['Cache-Control'] = 'no-store'
    return response, 200


@auth_bp.route('/me/general-preferences', methods=['GET', 'PUT', 'DELETE'])
@jwt_required()
def user_general_preferences():
    from app.models.preferences import UserGeneralPreference
    from app.services.user_preferences import DEFAULTS, ZOOM_LEVELS, general_preferences
    from app.utils.report_catalog import accessible_reports

    user = db.session.get(User, int(get_jwt_identity()))
    if not user or not user.is_active:
        return jsonify(msg='Unauthorized'), 401
    reports = accessible_reports(user)
    preference = db.session.get(UserGeneralPreference, user.id)
    if request.method == 'PUT':
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or set(data) != set(DEFAULTS):
            return jsonify(msg='Provide appearance, table_density, landing_page and default_zoom only.'), 400
        if (data['appearance'] not in ('light', 'dark', 'system')
                or data['table_density'] not in ('comfortable', 'compact')
                or type(data['default_zoom']) is not int or data['default_zoom'] not in ZOOM_LEVELS
                or not isinstance(data['landing_page'], str)):
            return jsonify(msg='Invalid general preferences.'), 400
        allowed = {'/', *(report['href'] for report in reports)}
        if data['landing_page'] not in allowed:
            return jsonify(msg='Choose a landing page you can access.'), 403
        if preference is None:
            preference = UserGeneralPreference(user_id=user.id)
            db.session.add(preference)
        for key, value in data.items():
            setattr(preference, key, value)
        db.session.commit()
    elif request.method == 'DELETE' and preference is not None:
        db.session.delete(preference)
        db.session.commit()
    response = jsonify(preferences=general_preferences(user, reports), reports=reports)
    response.headers['Cache-Control'] = 'no-store'
    return response


@auth_bp.route('/me/sidebar-preferences', methods=['GET', 'PUT', 'DELETE'])
@jwt_required()
def sidebar_preferences():
    from app.models.sidebar import UserSidebarPreference
    from app.utils.report_catalog import accessible_reports, personal_sidebar

    user = db.session.get(User, int(get_jwt_identity()))
    if not user or not user.is_active:
        return jsonify(msg='Unauthorized'), 401
    reports = accessible_reports(user)
    allowed = {report['id'] for report in reports}
    preference = db.session.get(UserSidebarPreference, user.id)

    if request.method == 'PUT':
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or set(data) != {'report_ids'}:
            return jsonify(msg='Provide report_ids only.'), 400
        report_ids = data['report_ids']
        if (not isinstance(report_ids, list) or len(report_ids) > len(allowed)
                or any(not isinstance(value, str) for value in report_ids)
                or len(set(report_ids)) != len(report_ids)):
            return jsonify(msg='Report IDs must be a unique list of accessible reports.'), 400
        if any(report_id not in allowed for report_id in report_ids):
            return jsonify(msg='One or more reports are no longer available to you. Reload and try again.'), 403
        if preference is None:
            preference = UserSidebarPreference(user_id=user.id)
            db.session.add(preference)
        preference.report_ids = report_ids
        db.session.commit()
    elif request.method == 'DELETE':
        if preference is not None:
            db.session.delete(preference)
            db.session.commit()
        preference = None

    defaults = build_menu_tree(str(user.id))
    response = jsonify(
        reports=reports,
        report_ids=([value for value in preference.report_ids if value in allowed]
                    if preference is not None else None),
        default_menus=defaults,
        sidebar_menus=personal_sidebar(user, defaults),
    )
    response.headers['Cache-Control'] = 'no-store'
    return response


@auth_bp.route('/logout', methods=['POST'])
def logout():
    session.clear()
    response = jsonify({"msg": "Logged out successfully"})
    response.delete_cookie('access_token')
    return response, 200

@auth_bp.route('/update-password', methods=['POST'])
def update_password():
    if 'user_id' not in session:
        return jsonify({"msg": "Unauthorized"}), 401
    
    data = request.json
    current_password = data.get('current_password')
    new_password = data.get('new_password')
    confirm_password = data.get('confirm_password')
    
    if not all([current_password, new_password, confirm_password]):
        return jsonify({"msg": "Missing required fields"}), 400
        
    if new_password != confirm_password:
        return jsonify({"msg": "New passwords do not match"}), 400
        
    if current_password == new_password:
        return jsonify({"msg": "New password cannot be the same as current password"}), 400
        
    is_valid, error_msg = validate_password_strength(new_password)
    if not is_valid:
        return jsonify({"msg": error_msg}), 400
        
    user = User.query.filter_by(user_id=session['user_id']).first()
    if not user or not user.check_password(current_password):
        return jsonify({"msg": "Incorrect current password"}), 401
        
    was_forced = user.must_reset_password
    user.set_password(new_password)
    user.session_version += 1
    user.must_reset_password = False
    session['must_reset_password'] = False
    
    # Log history
    history = UserPasswordHistory(
        target_user_id=user.id,
        changed_by_id=user.id # Self-update
    )
    db.session.add(history)
    
    # Audit log
    db.session.add(AuditLog(
        user_id=user.id,
        action="UPDATE_PASSWORD",
        target_type="USER",
        target_id=str(user.id),
        details={
            "method": "self-service",
            "is_forced": was_forced
        }
    ))
    
    db.session.commit()
    
    return jsonify({"msg": "Password updated successfully"}), 200

@auth_bp.route('/debug/auth-status/<user_id>', methods=['GET'])
@jwt_required()
def get_auth_status(user_id):
    # Check if requester is admin
    admin_id = get_jwt_identity()
    admin = User.query.get(admin_id)
    from app.utils.access_policy import effective_roles
    if not admin or 'ADMIN' not in effective_roles(admin):
        return jsonify({"msg": "Admin access required"}), 403

    user = User.query.filter_by(user_id=user_id).first()
    if not user:
        return jsonify({"msg": "User not found"}), 404

    return jsonify({
        "user_id": user.user_id,
        "failed_attempt_count": user.failed_attempt_count,
        "lockout_until": user.lockout_until.isoformat() if user.lockout_until else None,
        "is_locked_out": auth_service.is_locked_out(user),
        "last_failed_at": user.last_failed_at.isoformat() if user.last_failed_at else None,
        "last_login_at": user.last_login_at.isoformat() if user.last_login_at else None,
        "last_login_ip": user.last_login_ip
    }), 200

@auth_bp.route('/debug/recent-logs', methods=['GET'])
@jwt_required()
@require_role('ADMIN')
def get_recent_logs():
    """Debug endpoint to see recent login attempts (Admin only)"""
    logs = LoginAttemptLog.query.order_by(LoginAttemptLog.timestamp.desc()).limit(50).all()
    return jsonify([{
        "id": log.id,
        "username": encode_log_text(log.username_submitted),
        "ip": encode_log_text(log.ip_address),
        "status": encode_log_text(log.status),
        "reason": encode_log_text(log.failure_reason),
        "html_encoded": True,
        "timestamp": log.timestamp.isoformat() + 'Z' if log.timestamp else None
    } for log in logs])

from sqlalchemy import or_

@auth_bp.route('/my-login-activity', methods=['GET'])
@jwt_required()
def get_my_login_activity():
    """Return only the authenticated account's session and login attempts."""
    user = db.session.get(User, int(get_jwt_identity()))
    if not user or not user.is_active:
        return jsonify(msg='Unauthorized'), 401

    page = max(1, request.args.get('page', 1, type=int))
    pagination = LoginAttemptLog.query.filter(
        LoginAttemptLog.user_id == user.user_id
    ).order_by(LoginAttemptLog.timestamp.desc(), LoginAttemptLog.id.desc()).paginate(
        page=page, per_page=10, error_out=False
    )
    issued_at = get_jwt().get('iat')
    response = jsonify(
        current_session={
            'username': user.username,
            'user_id': user.user_id,
            'login_at': datetime.utcfromtimestamp(issued_at).isoformat() + 'Z' if issued_at else None,
            'last_activity_at': datetime.utcnow().isoformat() + 'Z',
            'ip_address': request.remote_addr,
            'user_agent': request.headers.get('User-Agent'),
            'status': 'Active',
        },
        logs=[{
            'timestamp': log.timestamp.isoformat() + 'Z' if log.timestamp else None,
            'ip_address': log.ip_address,
            'status': log.status,
            'failure_reason': log.failure_reason,
        } for log in pagination.items],
        page=pagination.page, pages=pagination.pages, total=pagination.total,
    )
    response.headers['Cache-Control'] = 'no-store'
    return response


@auth_bp.route('/login-logs', methods=['GET'])
@jwt_required()
@require_role('ADMIN')
def get_login_logs():
    """Get paginated login logs (Admin only)"""
    
    page = request.args.get('page', 1, type=int)
    per_page = request.args.get('per_page', 10, type=int)
    
    # Robust join to find the user name even if log mapping is inconsistent
    query = db.session.query(LoginAttemptLog, User.username).outerjoin(
        User, or_(
            LoginAttemptLog.user_id == User.user_id,
            LoginAttemptLog.username_submitted == User.user_id,
            LoginAttemptLog.username_submitted == User.username
        )
    )
    
    pagination = query.order_by(LoginAttemptLog.timestamp.desc()).paginate(
        page=page, per_page=per_page, error_out=False
    )
    
    return jsonify({
        "logs": [{
            "id": log.id,
            "user_code": encode_log_text(log.user_id if log.user_id else log.username_submitted),
            "user_name": encode_log_text(username if username else "-"),
            "ip": encode_log_text(log.ip_address),
            "status": encode_log_text(log.status),
            "reason": encode_log_text(log.failure_reason),
            "html_encoded": True,
            "timestamp": log.timestamp.isoformat() + 'Z' if log.timestamp else None
        } for log, username in pagination.items],
        "total": pagination.total,
        "pages": pagination.pages,
        "current_page": pagination.page
    }), 200
