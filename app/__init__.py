import os
import json
import shutil
import sys
from datetime import date, timedelta
from pathlib import Path

from flask import Flask, redirect, request, url_for
from flask_login import current_user, logout_user
from sqlalchemy import event, text
from sqlalchemy.engine import Engine

from .auth import auth_bp
from .clients import clients_bp
from .extensions import db, login_manager
from .main import main_bp
from .models import User
from .pipeline import pipeline_bp
from .projects import projects_bp


def is_frozen():
    return getattr(sys, "frozen", False)


def get_runtime_base_dir():
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def get_resource_base_dir():
    if is_frozen():
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    return Path(__file__).resolve().parent.parent


class Config:
    SECRET_KEY = os.environ.get("SECRET_KEY", "change-this-secret-key")
    BASE_DIR = get_runtime_base_dir()
    RESOURCE_DIR = get_resource_base_dir()
    INSTANCE_DIR = BASE_DIR / "instance"
    SQLALCHEMY_DATABASE_URI = f"sqlite:///{(INSTANCE_DIR / 'app.db').as_posix()}"
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    UPLOAD_FOLDER = BASE_DIR / "uploads"
    MAX_CONTENT_LENGTH = 16 * 1024 * 1024
    TRIAL_FILE = BASE_DIR / "trial.json"
    TRIAL_DAYS =7


@event.listens_for(Engine, "connect")
def configure_sqlite(connection, _):
    if type(connection).__module__.split(".", 1)[0] != "sqlite3":
        return
    cursor = connection.cursor()
    cursor.execute("PRAGMA journal_mode=MEMORY")
    cursor.execute("PRAGMA synchronous=OFF")
    cursor.execute("PRAGMA temp_store=MEMORY")
    cursor.close()


def create_app():
    resource_app_dir = Config.RESOURCE_DIR / "app"
    app = Flask(
        __name__,
        instance_relative_config=False,
        template_folder=str(resource_app_dir / "templates"),
        static_folder=str(resource_app_dir / "static"),
    )
    app.config.from_object(Config)

    sync_distribution_files(app)
    app.config["INSTANCE_DIR"].mkdir(parents=True, exist_ok=True)
    app.config["UPLOAD_FOLDER"].mkdir(parents=True, exist_ok=True)
    ensure_trial_file(app)

    db.init_app(app)
    login_manager.init_app(app)

    app.register_blueprint(auth_bp)
    app.register_blueprint(main_bp)
    app.register_blueprint(clients_bp)
    app.register_blueprint(projects_bp)
    app.register_blueprint(pipeline_bp)

    register_cli_commands(app)
    register_trial_hooks(app)

    return app


def sync_distribution_files(app):
    resource_dir = app.config["RESOURCE_DIR"]
    base_dir = app.config["BASE_DIR"]

    copy_path_if_missing(resource_dir / "instance", base_dir / "instance")
    copy_path_if_missing(resource_dir / "uploads", base_dir / "uploads")
    copy_path_if_missing(resource_dir / "trial.json", base_dir / "trial.json")


def copy_path_if_missing(source, destination):
    if not source.exists() or destination.exists():
        return

    if source.is_dir():
        shutil.copytree(source, destination)
        return

    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)


def ensure_trial_file(app):
    trial_file = app.config["TRIAL_FILE"]
    today = date.today().isoformat()

    if trial_file.exists():
        try:
            payload = json.loads(trial_file.read_text(encoding="utf-8"))
        except (OSError, TypeError, json.JSONDecodeError):
            payload = {}
    else:
        payload = {}

    payload.setdefault("start_date", today)
    payload["trial_days"] = app.config["TRIAL_DAYS"]
    payload.setdefault("last_run_date", today)
    trial_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def get_trial_status(app):
    trial_days = int(app.config["TRIAL_DAYS"])
    trial_file = app.config["TRIAL_FILE"]

    if not trial_file.exists():
        ensure_trial_file(app)

    try:
        payload = json.loads(trial_file.read_text(encoding="utf-8"))
        start_date = date.fromisoformat(payload["start_date"])
        last_run_date = date.fromisoformat(payload["last_run_date"])
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
        return {
            "expired": True,
            "start_date": None,
            "expiry_date": None,
            "last_run_date": None,
            "trial_days": trial_days,
            "block_reason": "invalid_trial_state",
        }

    today = date.today()
    if today < last_run_date:
        return {
            "expired": True,
            "start_date": start_date,
            "expiry_date": start_date + timedelta(days=trial_days),
            "last_run_date": last_run_date,
            "trial_days": trial_days,
            "block_reason": "clock_rollback_detected",
        }

    payload["last_run_date"] = today.isoformat()
    trial_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    expiry_date = start_date + timedelta(days=trial_days)

    return {
        "expired": today >= expiry_date,
        "start_date": start_date,
        "expiry_date": expiry_date,
        "last_run_date": today,
        "trial_days": trial_days,
        "block_reason": "trial_expired" if today >= expiry_date else None,
    }


def register_trial_hooks(app):
    @app.context_processor
    def inject_trial_status():
        return {"trial_status": get_trial_status(app)}

    @app.before_request
    def enforce_trial():
        return
        if request.endpoint is None:
            return None

        if request.endpoint == "static" or request.endpoint == "main.trial_expired":
            return None

        trial_status = get_trial_status(app)
        if not trial_status["expired"]:
            return None

        if current_user.is_authenticated:
            logout_user()

        return redirect(url_for("main.trial_expired"))


@login_manager.user_loader
def load_user(user_id):
    return User.query.get(int(user_id))


def register_cli_commands(app):
    import click
    from werkzeug.security import generate_password_hash

    @app.cli.command("init-db")
    def init_db():
        db.create_all()
        click.echo("Database initialized.")

    @app.cli.command("upgrade-db")
    def upgrade_db():
        db.create_all()
        inspector = db.inspect(db.engine)
        user_columns = {column["name"] for column in inspector.get_columns("user")}
        client_columns = {column["name"] for column in inspector.get_columns("client")}
        project_columns = {column["name"] for column in inspector.get_columns("project")}
        pipeline_columns = {column["name"] for column in inspector.get_columns("pipeline_record")}
        user_column_definitions = {
            "email": "VARCHAR(120)",
            "role": "VARCHAR(20) DEFAULT 'admin'",
        }
        client_column_definitions = {
            "created_by_id": "INTEGER",
            "sales_responsible": "VARCHAR(120)",
            "executive_manager": "VARCHAR(120)",
        }

        column_definitions = {
            "created_by_id": "INTEGER",
            "location": "VARCHAR(180)",
            "start_date": "DATE",
            "end_date": "DATE",
            "progress": "INTEGER DEFAULT 0",
        }
        pipeline_column_definitions = {
            "created_by_id": "INTEGER",
            "company_name": "VARCHAR(140)",
            "client_name": "VARCHAR(140)",
            "phone": "VARCHAR(50)",
            "email": "VARCHAR(120)",
            "consultant": "VARCHAR(140)",
            "project_type": "VARCHAR(120)",
            "year": "INTEGER",
            "project_code": "VARCHAR(80)",
            "sequence_number": "INTEGER",
            "follow_up_date": "DATE",
            "notes": "TEXT",
        }

        with db.engine.begin() as connection:
            for column_name, column_type in user_column_definitions.items():
                if column_name not in user_columns:
                    connection.execute(
                        text(f"ALTER TABLE user ADD COLUMN {column_name} {column_type}")
                    )
            for column_name, column_type in client_column_definitions.items():
                if column_name not in client_columns:
                    connection.execute(
                        text(f"ALTER TABLE client ADD COLUMN {column_name} {column_type}")
                    )
            for column_name, column_type in column_definitions.items():
                if column_name not in project_columns:
                    connection.execute(
                        text(f"ALTER TABLE project ADD COLUMN {column_name} {column_type}")
                    )
            for column_name, column_type in pipeline_column_definitions.items():
                if column_name not in pipeline_columns:
                    connection.execute(
                        text(f"ALTER TABLE pipeline_record ADD COLUMN {column_name} {column_type}")
                    )
            connection.execute(
                text(
                    """
                    UPDATE pipeline_record
                    SET stage = CASE
                        WHEN stage = 'Approved' THEN 'Awarded'
                        WHEN stage = 'Rejected' THEN 'Lost'
                        WHEN stage IN ('Pending', 'Planned') THEN 'Lead'
                        ELSE stage
                    END
                    """
                )
            )
            connection.execute(
                text(
                    """
                    UPDATE user
                    SET role = CASE
                        WHEN role IS NULL OR role = '' THEN
                            CASE WHEN is_admin = 1 THEN 'admin' ELSE 'sales' END
                        ELSE role
                    END
                    """
                )
            )

        click.echo("Database upgrade completed.")

    @app.cli.command("create-admin")
    @click.option("--username", prompt=True)
    @click.option("--password", prompt=True, hide_input=True, confirmation_prompt=True)
    def create_admin(username, password):
        existing_user = User.query.filter_by(username=username).first()
        if existing_user:
            click.echo("Admin user already exists.")
            return

        admin = User(
            username=username,
            email=f"{username}@local.test",
            password_hash=generate_password_hash(password),
            role="admin",
            is_admin=True,
        )
        db.session.add(admin)
        db.session.commit()
        click.echo(f"Admin user '{username}' created.")
