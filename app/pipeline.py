from datetime import date
from io import BytesIO

from flask import Blueprint, flash, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required
from sqlalchemy import func
from sqlalchemy import or_

from .extensions import db
from .models import Client, PipelineNote, PipelineRecord, Project
from .projects import PROJECT_STATUSES
from .utils import admin_required, apply_role_scope, get_scoped_record_or_404, parse_date, parse_progress, validate_project_dates


PIPELINE_STAGES = ["Lead", "Tender", "Submitted", "Negotiation", "Awarded", "Lost"]
PIPELINE_LOCATIONS = ["rdh", "abh", "qas", "ged"]
PIPELINE_PROJECT_TYPES = ["ff", "lc", "hvac", "plu", "mep", "civ"]

pipeline_bp = Blueprint("pipeline", __name__, url_prefix="/pipeline")
PIPELINE_FILTERS = PIPELINE_STAGES


def render_pipeline_form(record, clients):
    if record and record.sequence_number is not None:
        preview_sequence = record.sequence_number
    else:
        preview_sequence = get_next_sequence_number()

    preview_project_code = ""
    if record and record.location and record.year and record.project_type:
        preview_project_code = build_project_code(preview_sequence, record.location, record.year, record.project_type)

    return render_template(
        "pipeline/form.html",
        record=record,
        clients=clients,
        pipeline_stages=PIPELINE_STAGES,
        project_statuses=PROJECT_STATUSES,
        preview_sequence=preview_sequence,
        preview_project_code=preview_project_code,
    )


@pipeline_bp.route("/")
@login_required
@admin_required
def list_pipeline_records():
    search_query = request.args.get("q", "").strip()
    selected_filter = request.args.get("status", "").strip()
    selected_location = request.args.get("location", "").strip().lower()
    selected_project_type = request.args.get("project_type", "").strip().lower()
    records_query = apply_role_scope(PipelineRecord.query, PipelineRecord).order_by(PipelineRecord.created_at.desc())

    if search_query:
        like_query = f"%{search_query}%"
        records_query = records_query.filter(
            or_(
                PipelineRecord.project_code.ilike(like_query),
                PipelineRecord.client_name.ilike(like_query),
                PipelineRecord.company_name.ilike(like_query),
            )
        )
    if selected_filter in PIPELINE_FILTERS:
        records_query = records_query.filter(PipelineRecord.stage == selected_filter)
    if selected_location in PIPELINE_LOCATIONS:
        records_query = records_query.filter(PipelineRecord.location == selected_location)
    if selected_project_type in PIPELINE_PROJECT_TYPES:
        records_query = records_query.filter(PipelineRecord.project_type == selected_project_type)

    records = records_query.all()
    return render_template(
        "pipeline/list.html",
        records=records,
        pipeline_stages=PIPELINE_STAGES,
        pipeline_filters=PIPELINE_FILTERS,
        search_query=search_query,
        selected_filter=selected_filter,
        location_filters=PIPELINE_LOCATIONS,
        project_type_filters=PIPELINE_PROJECT_TYPES,
        selected_location=selected_location,
        selected_project_type=selected_project_type,
    )


@pipeline_bp.route("/<int:record_id>")
@login_required
@admin_required
def pipeline_record_detail(record_id):
    record = get_scoped_record_or_404(PipelineRecord, record_id)
    notes = PipelineNote.query.filter_by(pipeline_id=record.id).order_by(PipelineNote.created_at.desc()).all()
    return render_template("pipeline/detail.html", record=record, notes=notes)


@pipeline_bp.route("/new", methods=["GET", "POST"])
@login_required
@admin_required
def create_pipeline_record():
    clients = apply_role_scope(Client.query, Client).order_by(Client.name.asc()).all()

    if request.method == "POST":
        try:
            record = build_pipeline_record_from_form(request.form)
        except ValueError as exc:
            flash(str(exc), "danger")
            draft_record = build_pipeline_draft_from_form(request.form)
            return render_pipeline_form(draft_record, clients)

        db.session.add(record)
        db.session.flush()
        initial_note = request.form.get("notes", "").strip()
        if initial_note:
            db.session.add(PipelineNote(pipeline_id=record.id, note=initial_note))
        db.session.commit()
        flash("Pipeline record created successfully.", "success")
        return redirect(url_for("pipeline.pipeline_record_detail", record_id=record.id))

    return render_pipeline_form(None, clients)


@pipeline_bp.route("/<int:record_id>/edit", methods=["GET", "POST"])
@login_required
@admin_required
def edit_pipeline_record(record_id):
    record = get_scoped_record_or_404(PipelineRecord, record_id)
    clients = apply_role_scope(Client.query, Client).order_by(Client.name.asc()).all()

    if request.method == "POST":
        try:
            updated = build_pipeline_record_from_form(request.form, existing_record=record)
        except ValueError as exc:
            flash(str(exc), "danger")
            draft_record = build_pipeline_draft_from_form(request.form, record.id, record.converted_project_id)
            return render_pipeline_form(draft_record, clients)

        record.client_id = updated.client_id
        record.name = updated.name
        record.company_name = updated.company_name
        record.client_name = updated.client_name
        record.phone = updated.phone
        record.email = updated.email
        record.consultant = updated.consultant
        record.location = updated.location
        record.project_type = updated.project_type
        record.year = updated.year
        record.project_code = updated.project_code
        record.sequence_number = updated.sequence_number
        record.start_date = updated.start_date
        record.end_date = updated.end_date
        record.follow_up_date = updated.follow_up_date
        record.progress = updated.progress
        record.project_status = updated.project_status
        record.stage = updated.stage
        record.budget = updated.budget
        new_note = request.form.get("new_note", "").strip()
        if new_note:
            db.session.add(PipelineNote(pipeline_id=record.id, note=new_note))
        db.session.commit()
        flash("Pipeline record updated.", "success")
        return redirect(url_for("pipeline.pipeline_record_detail", record_id=record.id))

    return render_pipeline_form(record, clients)


@pipeline_bp.route("/<int:record_id>/convert", methods=["POST"])
@login_required
@admin_required
def convert_pipeline_record(record_id):
    record = get_scoped_record_or_404(PipelineRecord, record_id)

    if record.converted_project_id:
        flash("This record has already been converted to a project.", "warning")
        return redirect(url_for("pipeline.list_pipeline_records"))

    if record.stage != "Awarded":
        flash("Only awarded pipeline records can be converted.", "warning")
        return redirect(url_for("pipeline.list_pipeline_records"))

    project = Project(
        created_by_id=current_user.id,
        client_id=record.client_id,
        name=record.name,
        location=record.location,
        start_date=record.start_date,
        end_date=record.end_date,
        progress=record.progress,
        status=record.project_status,
        description=record.description,
        deadline=record.end_date,
        budget=record.budget,
    )
    db.session.add(project)
    db.session.flush()

    record.converted_project_id = project.id
    db.session.commit()
    flash("Awarded record converted to project successfully.", "success")
    return redirect(url_for("projects.project_detail", project_id=project.id))


@pipeline_bp.route("/delete_all_records", methods=["POST"])
@login_required
@admin_required
def delete_all_records():
    if getattr(current_user, "role", "admin") != "admin":
        flash("Only admin users can delete all pipeline records.", "danger")
        return redirect(url_for("pipeline.list_pipeline_records"))

    db.session.query(PipelineNote).delete()
    db.session.query(PipelineRecord).delete()
    db.session.commit()
    flash("All pipeline records were deleted successfully.", "success")
    return redirect(url_for("pipeline.list_pipeline_records"))


@pipeline_bp.route("/export_excel")
@login_required
@admin_required
def export_excel():
    records = apply_role_scope(PipelineRecord.query, PipelineRecord).order_by(PipelineRecord.created_at.desc()).all()
    workbook_xml = build_pipeline_excel(records)
    buffer = BytesIO(workbook_xml.encode("utf-8"))
    buffer.seek(0)
    report_date = date.today().strftime("%Y-%m-%d")
    return send_file(
        buffer,
        as_attachment=True,
        download_name=f"pipeline-records-{report_date}.xls",
        mimetype="application/vnd.ms-excel",
    )


def parse_optional_int(value, field_label):
    cleaned = (value or "").strip()
    if not cleaned:
        return None
    try:
        return int(cleaned)
    except ValueError as exc:
        raise ValueError(f"{field_label} must be a whole number.") from exc


def get_next_sequence_number(existing_record_id=None):
    max_sequence_query = db.session.query(func.max(PipelineRecord.sequence_number))
    if existing_record_id is not None:
        max_sequence_query = max_sequence_query.filter(PipelineRecord.id != existing_record_id)
    max_sequence = max_sequence_query.scalar() or 0
    return max_sequence + 1


def build_project_code(sequence_number, location, year, project_type):
    return f"PR{sequence_number:04d}{location.upper()}{year}{project_type.upper()}"


def build_record_name(company_name, project_type):
    company = (company_name or "").strip()
    project = (project_type or "").strip().upper()
    if company and project:
        return f"{company} - {project}"
    return company or project


def escape_excel_xml(value):
    text = "" if value is None else str(value)
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def excel_cell(value):
    return f'<Cell><Data ss:Type="String">{escape_excel_xml(value)}</Data></Cell>'


def build_pipeline_excel(records):
    headers = [
        "Record Name",
        "Project Code",
        "Company Name",
        "Client Name",
        "Phone",
        "Email",
        "Status",
        "Project Type",
        "Location",
        "Year",
        "Sequence Number",
        "Follow Up Date",
    ]
    rows = []
    for record in records:
        rows.append(
            [
                record.name,
                record.project_code or "",
                record.company_name or (record.client.company if record.client else ""),
                record.client_name or (record.client.name if record.client else ""),
                record.phone or "",
                record.email or "",
                record.stage,
                record.project_type.upper() if record.project_type else "",
                record.location.upper() if record.location else "",
                record.year or "",
                record.sequence_number or "",
                record.follow_up_date.strftime("%Y-%m-%d") if record.follow_up_date else "",
            ]
        )

    header_xml = "".join(excel_cell(header) for header in headers)
    rows_xml = []
    for row in rows:
        row_xml = "".join(excel_cell(value) for value in row)
        rows_xml.append(f"<Row>{row_xml}</Row>")

    return (
        '<?xml version="1.0"?>'
        '<?mso-application progid="Excel.Sheet"?>'
        '<Workbook xmlns="urn:schemas-microsoft-com:office:spreadsheet" '
        'xmlns:o="urn:schemas-microsoft-com:office:office" '
        'xmlns:x="urn:schemas-microsoft-com:office:excel" '
        'xmlns:ss="urn:schemas-microsoft-com:office:spreadsheet" '
        'xmlns:html="http://www.w3.org/TR/REC-html40">'
        '<Worksheet ss:Name="Pipeline">'
        "<Table>"
        f"<Row>{header_xml}</Row>"
        f"{''.join(rows_xml)}"
        "</Table>"
        "</Worksheet>"
        "</Workbook>"
    )


def build_pipeline_record_from_form(form, existing_record=None):
    client_id = form.get("client_id")
    if not client_id:
        raise ValueError("Client is required.")

    start_date = parse_date(form.get("start_date", "").strip())
    end_date = parse_date(form.get("end_date", "").strip())
    follow_up_date = parse_date(form.get("follow_up_date", "").strip())
    progress = parse_progress(form.get("progress", "").strip())
    year = parse_optional_int(form.get("year"), "Year")
    validate_project_dates(start_date, end_date)

    stage = form.get("stage", "Lead").strip()
    if stage not in PIPELINE_STAGES:
        raise ValueError("Please choose a valid pipeline status.")

    location = form.get("location", "").strip().lower()
    if not location:
        raise ValueError("Location is required to generate the project code.")

    project_type = form.get("project_type", "").strip().lower()
    if not project_type:
        raise ValueError("Project type is required to generate the project code.")

    if year is None:
        raise ValueError("Year is required to generate the project code.")

    company_name = form.get("company_name", "").strip()
    name = build_record_name(company_name, project_type)
    if not name:
        raise ValueError("Company name and project type are required to generate the record name.")

    if existing_record and existing_record.sequence_number is not None:
        sequence_number = existing_record.sequence_number
    else:
        sequence_number = get_next_sequence_number(existing_record.id if existing_record else None)

    project_code = build_project_code(sequence_number, location, year, project_type)

    return PipelineRecord(
        created_by_id=current_user.id,
        client_id=int(client_id),
        name=name,
        company_name=company_name,
        client_name=form.get("client_name", "").strip(),
        phone=form.get("phone", "").strip(),
        email=form.get("email", "").strip(),
        consultant=form.get("consultant", "").strip(),
        location=location,
        project_type=project_type,
        year=year,
        project_code=project_code,
        sequence_number=sequence_number,
        start_date=start_date,
        end_date=end_date,
        follow_up_date=follow_up_date,
        progress=progress,
        project_status=form.get("project_status", "Planned").strip(),
        stage=stage,
        description=form.get("description", "").strip(),
        notes="",
        budget=float(form.get("budget", "").strip()) if form.get("budget", "").strip() else None,
    )


def build_pipeline_draft_from_form(form, record_id=None, converted_project_id=None):
    year = parse_optional_int(form.get("year"), "Year")
    location = form.get("location", "").strip().lower()
    project_type = form.get("project_type", "").strip().lower()
    company_name = form.get("company_name", "").strip()
    draft = PipelineRecord(
        client_id=int(form.get("client_id")) if form.get("client_id") else None,
        name=build_record_name(company_name, project_type),
        company_name=company_name,
        client_name=form.get("client_name", "").strip(),
        phone=form.get("phone", "").strip(),
        email=form.get("email", "").strip(),
        consultant=form.get("consultant", "").strip(),
        location=location,
        project_type=project_type,
        year=year,
        start_date=parse_date(form.get("start_date", "").strip()),
        end_date=parse_date(form.get("end_date", "").strip()),
        follow_up_date=parse_date(form.get("follow_up_date", "").strip()),
        progress=parse_progress(form.get("progress", "0").strip()),
        project_status=form.get("project_status", "Planned").strip(),
        stage=form.get("stage", "Lead").strip(),
        description=form.get("description", "").strip(),
        notes="",
        budget=float(form.get("budget", "").strip()) if form.get("budget", "").strip() else None,
    )
    draft.id = record_id
    draft.converted_project_id = converted_project_id
    if location and project_type and year is not None:
        draft.sequence_number = get_next_sequence_number(record_id)
        draft.project_code = build_project_code(draft.sequence_number, location, year, project_type)
    return draft
