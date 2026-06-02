from datetime import datetime
from functools import wraps
from pathlib import Path
from uuid import uuid4

from flask import abort, current_app
from flask_login import current_user
from werkzeug.utils import secure_filename

VALID_ROLES = {"admin", "sales", "manager"}


def get_user_role(user=None):
    user = user or current_user
    role = getattr(user, "role", None)
    if role in VALID_ROLES:
        return role
    if getattr(user, "is_admin", False):
        return "admin"
    return None


def can_view_all_records(user=None):
    return get_user_role(user) in {"admin", "manager"}


def admin_required(view):
    @wraps(view)
    def wrapped_view(*args, **kwargs):
        if not current_user.is_authenticated:
            return current_app.login_manager.unauthorized()
        if get_user_role() not in VALID_ROLES:
            abort(403)
        return view(*args, **kwargs)

    return wrapped_view


def apply_role_scope(query, model, user=None):
    user = user or current_user
    if can_view_all_records(user):
        return query

    created_by_column = getattr(model, "created_by_id", None)
    if created_by_column is None:
        return query.filter(False)
    return query.filter(created_by_column == user.id)


def get_scoped_record_or_404(model, record_id, user=None):
    scoped_query = apply_role_scope(model.query, model, user)
    record = scoped_query.filter(model.id == record_id).first()
    if record is None:
        abort(404)
    return record


def save_uploaded_file(file_storage, group):
    if not file_storage or not file_storage.filename:
        return None, None

    original_name = secure_filename(file_storage.filename)
    extension = Path(original_name).suffix
    stored_name = f"{uuid4().hex}{extension}"

    target_dir = current_app.config["UPLOAD_FOLDER"] / group
    target_dir.mkdir(parents=True, exist_ok=True)
    file_storage.save(target_dir / stored_name)
    return stored_name, original_name


def parse_date(value):
    if not value:
        return None
    return datetime.strptime(value, "%Y-%m-%d").date()


def parse_progress(value):
    if value in (None, ""):
        return 0
    progress = int(value)
    if progress < 0 or progress > 100:
        raise ValueError("Progress must be between 0 and 100.")
    return progress


def validate_project_dates(start_date, end_date):
    if start_date and end_date and end_date < start_date:
        raise ValueError("End date must be after start date.")
