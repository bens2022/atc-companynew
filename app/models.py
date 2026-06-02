from datetime import datetime

from flask_login import UserMixin

from .extensions import db


class TimestampMixin:
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(
        db.DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
    )


class User(UserMixin, TimestampMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), default="admin", nullable=False)
    is_admin = db.Column(db.Boolean, default=True, nullable=False)


class Client(TimestampMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    created_by_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    created_by = db.relationship("User", foreign_keys=[created_by_id])
    name = db.Column(db.String(120), nullable=False)
    company = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(120), nullable=False)
    phone = db.Column(db.String(50))
    sales_responsible = db.Column(db.String(120))
    executive_manager = db.Column(db.String(120))
    status = db.Column(db.String(50), default="Active", nullable=False)
    notes = db.Column(db.Text)
    projects = db.relationship(
        "Project",
        backref="client",
        cascade="all, delete-orphan",
        lazy=True,
        order_by="desc(Project.created_at)",
    )
    pipeline_records = db.relationship(
        "PipelineRecord",
        backref="client",
        cascade="all, delete-orphan",
        lazy=True,
        order_by="desc(PipelineRecord.created_at)",
    )


class Project(TimestampMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    created_by_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    created_by = db.relationship("User", foreign_keys=[created_by_id])
    client_id = db.Column(db.Integer, db.ForeignKey("client.id"), nullable=False)
    name = db.Column(db.String(140), nullable=False)
    location = db.Column(db.String(180))
    start_date = db.Column(db.Date)
    end_date = db.Column(db.Date)
    progress = db.Column(db.Integer, default=0, nullable=False)
    description = db.Column(db.Text)
    status = db.Column(db.String(50), default="Planned", nullable=False)
    deadline = db.Column(db.Date)
    budget = db.Column(db.Float)
    files = db.relationship(
        "ProjectFile",
        backref="project",
        cascade="all, delete-orphan",
        lazy=True,
        order_by="desc(ProjectFile.created_at)",
    )
    reports = db.relationship(
        "ProjectReport",
        backref="project",
        cascade="all, delete-orphan",
        lazy=True,
        order_by="desc(ProjectReport.created_at)",
    )


class ProjectFile(TimestampMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey("project.id"), nullable=False)
    title = db.Column(db.String(160), nullable=False)
    stored_name = db.Column(db.String(255), nullable=False)
    original_name = db.Column(db.String(255), nullable=False)


class ProjectReport(TimestampMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey("project.id"), nullable=False)
    title = db.Column(db.String(160), nullable=False)
    summary = db.Column(db.Text)
    stored_name = db.Column(db.String(255))
    original_name = db.Column(db.String(255))


class PipelineRecord(TimestampMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    created_by_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    created_by = db.relationship("User", foreign_keys=[created_by_id])
    client_id = db.Column(db.Integer, db.ForeignKey("client.id"), nullable=False)
    name = db.Column(db.String(140), nullable=False)
    company_name = db.Column(db.String(140))
    client_name = db.Column(db.String(140))
    phone = db.Column(db.String(50))
    email = db.Column(db.String(120))
    consultant = db.Column(db.String(140))
    location = db.Column(db.String(180))
    project_type = db.Column(db.String(120))
    year = db.Column(db.Integer)
    project_code = db.Column(db.String(80))
    sequence_number = db.Column(db.Integer)
    start_date = db.Column(db.Date)
    end_date = db.Column(db.Date)
    follow_up_date = db.Column(db.Date)
    progress = db.Column(db.Integer, default=0, nullable=False)
    project_status = db.Column(db.String(50), default="Planned", nullable=False)
    stage = db.Column(db.String(50), default="Lead", nullable=False)
    description = db.Column(db.Text)
    notes = db.Column(db.Text)
    budget = db.Column(db.Float)
    converted_project_id = db.Column(db.Integer, db.ForeignKey("project.id"))
    converted_project = db.relationship("Project", foreign_keys=[converted_project_id])
    note_history = db.relationship(
        "PipelineNote",
        backref="pipeline_record",
        cascade="all, delete-orphan",
        lazy=True,
        order_by="desc(PipelineNote.created_at)",
    )


class PipelineNote(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    pipeline_id = db.Column(db.Integer, db.ForeignKey("pipeline_record.id"), nullable=False)
    note = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
