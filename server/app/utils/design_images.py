"""Shared UID-based design attachment lookup for stock report endpoints."""
from flask import request, jsonify
from urllib.parse import urlsplit


def normalize_design_image_url(value):
    image_url = (value or '').strip()
    parsed = urlsplit(image_url)
    if image_url and not parsed.scheme:
        return 'https://crystal.kalyanjewellers.company/' + image_url.lstrip('/')
    if image_url and parsed.scheme in ('http', 'https') and parsed.netloc:
        return image_url
    return None


def lookup_design_image_urls(design_uids, get_external_db_connection):
    """Fetch attachments for one gallery page using the granted external view."""
    if not design_uids:
        return {}
    connection = None
    try:
        connection = get_external_db_connection()
        connection.set_session(readonly=True)
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL statement_timeout = '15s'")
            placeholders = ', '.join(['%s'] * len(design_uids))
            cursor.execute(
                'SELECT design_uid, thumb_file_url FROM ext_view.vw_design_attachment '
                f'WHERE design_uid IN ({placeholders}) ORDER BY design_uid, thumb_file_url',
                tuple(design_uids),
            )
            result = {}
            for design_uid, url in cursor.fetchall():
                key = str(design_uid)
                if not result.get(key):
                    result[key] = normalize_design_image_url(url)
            return result
    finally:
        if connection is not None:
            connection.close()


def design_image_response(get_external_db_connection, logger):
    design_uid = request.args.get('design_uid', '').strip()
    if not design_uid:
        return jsonify(message='A design UID is required.'), 400

    connection = None
    try:
        connection = get_external_db_connection()
        connection.set_session(readonly=True)
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL statement_timeout = '15s'")
            cursor.execute(
                'SELECT design_uid, design_no, thumb_file_url '
                'FROM ext_view.vw_design_attachment WHERE design_uid = %s LIMIT 1',
                (design_uid,),
            )
            row = cursor.fetchone()
        image_url = normalize_design_image_url(row[2] if row else None)
        response = jsonify(design_uid=design_uid, image_url=image_url)
        response.headers['Cache-Control'] = 'no-store'
        return response
    except Exception:
        logger.exception('Unable to load design image')
        return jsonify(message='Unable to load the design image. Please try again.'), 503
    finally:
        if connection is not None:
            connection.close()
