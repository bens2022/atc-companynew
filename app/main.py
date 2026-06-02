import csv
from io import BytesIO, StringIO
from datetime import date, datetime, timedelta
from pathlib import Path
import struct
import re
import zipfile
import xml.etree.ElementTree as ET

from flask import Blueprint, current_app, flash, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required
from sqlalchemy import case, func
from werkzeug.utils import secure_filename
from werkzeug.security import generate_password_hash

from .extensions import db
from .models import Client, PipelineRecord, Project, User
from .utils import VALID_ROLES, admin_required, apply_role_scope


main_bp = Blueprint("main", __name__)


@main_bp.route("/")
def index():
    return render_template("index.html")


@main_bp.route("/trial-expired")
def trial_expired():
    return render_template("trial_expired.html"), 403


def render_user_management():
    users = User.query.order_by(User.created_at.desc(), User.username.asc()).all()
    return render_template("add_user.html", roles=["admin", "sales", "manager"], users=users)


@main_bp.route("/add_user", methods=["GET", "POST"])
@login_required
@admin_required
def add_user():
    if getattr(current_user, "role", "admin") != "admin":
        flash("Only admin users can create new users.", "danger")
        return redirect(url_for("main.dashboard"))

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        role = request.form.get("role", "").strip().lower()

        if not username:
            flash("Username is required.", "danger")
            return render_user_management()
        if not password:
            flash("Password is required.", "danger")
            return render_user_management()
        if role not in VALID_ROLES:
            flash("Please choose a valid role.", "danger")
            return render_user_management()
        if User.query.filter_by(username=username).first():
            flash("That username already exists.", "warning")
            return render_user_management()

        user = User(
            username=username,
            password_hash=generate_password_hash(password),
            role=role,
            is_admin=(role == "admin"),
        )
        db.session.add(user)
        db.session.commit()
        flash("User created successfully.", "success")
        return redirect(url_for("main.add_user"))

    return render_user_management()


@main_bp.route("/delete_user/<int:user_id>", methods=["POST"])
@login_required
def delete_user(user_id):
    if getattr(current_user, "role", "admin") != "admin":
        flash("Only admin users can delete users.", "danger")
        return redirect(url_for("main.dashboard"))

    user = User.query.get_or_404(user_id)
    if user.id == current_user.id:
        flash("You cannot delete your own account while signed in.", "warning")
        return redirect(url_for("main.add_user"))

    db.session.delete(user)
    db.session.commit()
    flash("User deleted successfully.", "success")
    return redirect(url_for("main.add_user"))


@main_bp.route("/dashboard")
@login_required
@admin_required
def dashboard():
    today = date.today()
    projects_query = apply_role_scope(Project.query, Project)
    pipeline_query = apply_role_scope(PipelineRecord.query, PipelineRecord)
    total_projects = projects_query.count()
    total_pipeline_records = pipeline_query.count()
    active_projects = projects_query.filter(Project.status == "In Progress").count()
    completed_projects = projects_query.filter(Project.status == "Completed").count()
    delayed_projects = projects_query.filter(Project.status == "Delayed").count()
    todays_follow_ups = pipeline_query.filter(PipelineRecord.follow_up_date == today).count()
    overdue_follow_ups = pipeline_query.filter(PipelineRecord.follow_up_date.isnot(None), PipelineRecord.follow_up_date < today).count()
    pipeline_status_order = ["Lead", "Tender", "Submitted", "Negotiation", "Awarded", "Lost"]

    stats = {
        "total_projects": total_projects,
        "pipeline_records": total_pipeline_records,
        "project_count": total_projects,
        "active_projects": active_projects,
        "completed_projects": completed_projects,
        "delayed_projects": delayed_projects,
        "todays_follow_ups": todays_follow_ups,
        "overdue_follow_ups": overdue_follow_ups,
    }
    status_counts = {
        "Planned": projects_query.filter(Project.status == "Planned").count(),
        "In Progress": active_projects,
        "Completed": completed_projects,
        "Delayed": delayed_projects,
    }
    chart_segments = build_chart_segments(status_counts, total_projects)
    pipeline_status_counts = {
        status: pipeline_query.filter(PipelineRecord.stage == status).count()
        for status in pipeline_status_order
    }

    recent_projects = projects_query.order_by(Project.created_at.desc()).limit(8).all()
    project_rows = [serialize_project(project) for project in recent_projects]

    return render_template(
        "dashboard.html",
        stats=stats,
        status_counts=status_counts,
        chart_segments=chart_segments,
        pipeline_status_counts=pipeline_status_counts,
        recent_projects=project_rows,
    )


@main_bp.route("/dashboard/export-pdf")
@login_required
@admin_required
def export_projects_pdf():
    projects = apply_role_scope(Project.query, Project).order_by(Project.created_at.desc()).all()
    project_rows = [serialize_project(project) for project in projects]
    pdf_bytes = build_projects_pdf(project_rows)
    pdf_buffer = BytesIO(pdf_bytes)
    pdf_buffer.seek(0)

    return send_file(
        pdf_buffer,
        mimetype="application/pdf",
        as_attachment=True,
        download_name="antar-al-gharbiya-projects-report.pdf",
    )


@main_bp.route("/reports")
@login_required
@admin_required
def reports():
    today = date.today()
    projects_query = apply_role_scope(Project.query, Project)
    pipeline_query = apply_role_scope(PipelineRecord.query, PipelineRecord)
    pipeline_status_order = ["Lead", "Tender", "Submitted", "Negotiation", "Awarded", "Lost"]
    location_order = ["rdh", "abh", "qas", "ged"]
    project_type_order = ["ff", "lc", "hvac", "plu", "mep", "civ"]

    report_summary = {
        "total_projects": pipeline_query.count(),
        "leads": pipeline_query.filter(PipelineRecord.stage == "Lead").count(),
        "won": pipeline_query.filter(PipelineRecord.stage == "Awarded").count(),
        "lost": pipeline_query.filter(PipelineRecord.stage == "Lost").count(),
    }
    total_summary_base = report_summary["total_projects"] or 1
    report_summary["leads_pct"] = round((report_summary["leads"] / total_summary_base) * 100)
    report_summary["won_pct"] = round((report_summary["won"] / total_summary_base) * 100)
    report_summary["lost_pct"] = round((report_summary["lost"] / total_summary_base) * 100)

    pipeline_report_rows = [
        {
            "status": status,
            "count": pipeline_query.filter(PipelineRecord.stage == status).count(),
        }
        for status in pipeline_status_order
    ]
    projects_by_location_rows = [
        {
            "location": location.upper(),
            "count": projects_query.filter(Project.location == location).count(),
        }
        for location in location_order
    ]
    projects_by_project_type_rows = [
        {
            "project_type": project_type.upper(),
            "count": pipeline_query.filter(PipelineRecord.project_type == project_type).count(),
        }
        for project_type in project_type_order
    ]
    top_location = max(projects_by_location_rows, key=lambda row: row["count"], default={"location": "N/A", "count": 0})
    top_project_type = max(
        projects_by_project_type_rows,
        key=lambda row: row["count"],
        default={"project_type": "N/A", "count": 0},
    )

    sales_performance_query = (
        db.session.query(
            User.username.label("username"),
            func.count(PipelineRecord.id).label("total_records"),
            func.sum(case((PipelineRecord.stage == "Awarded", 1), else_=0)).label("awarded_count"),
            func.sum(case((PipelineRecord.stage == "Lost", 1), else_=0)).label("lost_count"),
        )
        .outerjoin(PipelineRecord, PipelineRecord.created_by_id == User.id)
        .group_by(User.id, User.username)
        .order_by(User.username.asc())
    )

    if current_user.role == "sales":
        sales_performance_query = sales_performance_query.filter(User.id == current_user.id)
    sales_performance_rows = [
        {
            "username": row.username,
            "total_records": row.total_records or 0,
            "awarded_count": row.awarded_count or 0,
            "lost_count": row.lost_count or 0,
        }
        for row in sales_performance_query.all()
    ]

    todays_follow_up_records = (
        pipeline_query.filter(PipelineRecord.follow_up_date == today)
        .order_by(PipelineRecord.follow_up_date.asc(), PipelineRecord.created_at.desc())
        .all()
    )
    overdue_follow_up_records = (
        pipeline_query.filter(PipelineRecord.follow_up_date.isnot(None), PipelineRecord.follow_up_date < today)
        .order_by(PipelineRecord.follow_up_date.asc(), PipelineRecord.created_at.desc())
        .all()
    )

    return render_template(
        "reports.html",
        report_summary=report_summary,
        pipeline_report_rows=pipeline_report_rows,
        projects_by_location_rows=projects_by_location_rows,
        projects_by_project_type_rows=projects_by_project_type_rows,
        top_location=top_location,
        top_project_type=top_project_type,
        sales_performance_rows=sales_performance_rows,
        todays_follow_up_records=todays_follow_up_records,
        overdue_follow_up_records=overdue_follow_up_records,
    )


@main_bp.route("/reports/export-csv")
@login_required
@admin_required
def export_full_report_csv():
    clients = apply_role_scope(Client.query, Client).order_by(Client.created_at.desc()).all()
    projects = apply_role_scope(Project.query, Project).order_by(Project.created_at.desc()).all()
    pipeline_records = apply_role_scope(PipelineRecord.query, PipelineRecord).order_by(PipelineRecord.created_at.desc()).all()
    report_date = date.today().strftime("%Y-%m-%d")

    archive_buffer = BytesIO()
    with zipfile.ZipFile(archive_buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(f"clients-{report_date}.csv", build_clients_csv(clients))
        archive.writestr(f"projects-{report_date}.csv", build_projects_csv(projects))
        archive.writestr(f"pipeline-{report_date}.csv", build_pipeline_csv(pipeline_records))

    archive_buffer.seek(0)
    return send_file(
        archive_buffer,
        mimetype="application/zip",
        as_attachment=True,
        download_name=f"antar-al-gharbiya-full-report-{report_date}.zip",
    )


@main_bp.route("/upload-excel", methods=["GET", "POST"])
@login_required
@admin_required
def upload_excel():
    if request.method == "POST":
        excel_file = request.files.get("excel_file")
        if not excel_file or not excel_file.filename:
            flash("Please choose an Excel file to upload.", "warning")
            return redirect(url_for("main.upload_excel"))

        filename = secure_filename(excel_file.filename)
        if not filename.lower().endswith(".xlsx"):
            flash("Please upload an .xlsx file for import.", "warning")
            return redirect(url_for("main.upload_excel"))

        uploads_dir = current_app.config["UPLOAD_FOLDER"] / "excel"
        uploads_dir.mkdir(parents=True, exist_ok=True)
        target_path = uploads_dir / filename
        excel_file.save(target_path)

        try:
            inserted_count = import_pipeline_from_excel(target_path)
            db.session.commit()
        except ValueError as exc:
            db.session.rollback()
            flash(str(exc), "danger")
            return redirect(url_for("main.upload_excel"))
        except Exception:
            db.session.rollback()
            flash("The Excel file could not be imported. Please review the file and try again.", "danger")
            return redirect(url_for("main.upload_excel"))

        print(f"Inserted {inserted_count} pipeline records from {filename}")
        flash(f"Imported {inserted_count} pipeline records from '{filename}'.", "success")
        return redirect(url_for("main.upload_excel"))

    return render_template("upload_excel.html")


def serialize_project(project):
    return {
        "id": project.id,
        "name": project.name,
        "client_name": project.client.company,
        "status": project.status,
        "progress": project.progress if project.progress is not None else calculate_progress(project),
        "start_date": format_date(project.start_date),
        "end_date": format_date(project.end_date),
    }


def calculate_progress(project):
    if project.status == "Completed":
        return 100
    if project.status == "Planned":
        return 8
    if project.status == "Delayed":
        if project.start_date and project.end_date:
            return min(99, max(12, timeline_progress(project.start_date, project.end_date)))
        return 42
    if project.status == "In Progress":
        if project.start_date and project.end_date:
            return min(95, max(15, timeline_progress(project.start_date, project.end_date)))
        return 58
    return 0


def timeline_progress(start_date, end_date):
    today = date.today()
    total_days = (end_date - start_date).days
    if total_days <= 0:
        return 100 if today >= end_date else 0
    elapsed_days = (today - start_date).days
    progress = int((elapsed_days / total_days) * 100)
    return max(0, min(100, progress))


def format_date(value):
    if not value:
        return "TBD"
    return value.strftime("%Y-%m-%d")


def csv_date(value):
    if not value:
        return ""
    return value.strftime("%Y-%m-%d")


def build_csv_text(headers, rows):
    output = StringIO()
    writer = csv.writer(output)
    writer.writerow(headers)
    writer.writerows(rows)
    return output.getvalue()


def build_clients_csv(clients):
    return build_csv_text(
        [
            "ID",
            "Name",
            "Company",
            "Email",
            "Phone",
            "Sales Responsible",
            "Executive Manager",
            "Status",
            "Notes",
            "Created By",
            "Created At",
        ],
        [
            [
                client.id,
                client.name,
                client.company,
                client.email,
                client.phone or "",
                client.sales_responsible or "",
                client.executive_manager or "",
                client.status,
                client.notes or "",
                client.created_by.username if client.created_by else "",
                client.created_at.strftime("%Y-%m-%d %H:%M:%S") if client.created_at else "",
            ]
            for client in clients
        ],
    )


def build_projects_csv(projects):
    return build_csv_text(
        [
            "ID",
            "Project Name",
            "Client",
            "Location",
            "Status",
            "Progress",
            "Start Date",
            "End Date",
            "Budget",
            "Description",
            "Created By",
            "Created At",
        ],
        [
            [
                project.id,
                project.name,
                project.client.company if project.client else "",
                project.location or "",
                project.status,
                project.progress,
                csv_date(project.start_date),
                csv_date(project.end_date),
                project.budget if project.budget is not None else "",
                project.description or "",
                project.created_by.username if project.created_by else "",
                project.created_at.strftime("%Y-%m-%d %H:%M:%S") if project.created_at else "",
            ]
            for project in projects
        ],
    )


def build_pipeline_csv(pipeline_records):
    return build_csv_text(
        [
            "ID",
            "Record Name",
            "Client",
            "Company Name",
            "Client Name",
            "Phone",
            "Email",
            "Stage",
            "Project Status",
            "Consultant",
            "Project Code",
            "Location",
            "Project Type",
            "Year",
            "Sequence Number",
            "Follow Up Date",
            "Progress",
            "Budget",
            "Description",
            "Converted Project ID",
            "Created By",
            "Created At",
        ],
        [
            [
                record.id,
                record.name,
                record.client.company if record.client else "",
                record.company_name or "",
                record.client_name or "",
                record.phone or "",
                record.email or "",
                record.stage,
                record.project_status,
                record.consultant or "",
                record.project_code or "",
                record.location or "",
                record.project_type or "",
                record.year if record.year is not None else "",
                record.sequence_number if record.sequence_number is not None else "",
                csv_date(record.follow_up_date),
                record.progress,
                record.budget if record.budget is not None else "",
                record.description or "",
                record.converted_project_id or "",
                record.created_by.username if record.created_by else "",
                record.created_at.strftime("%Y-%m-%d %H:%M:%S") if record.created_at else "",
            ]
            for record in pipeline_records
        ],
    )


def build_chart_segments(status_counts, total_projects):
    palette = {
        "Planned": "#707980",
        "In Progress": "#346ea8",
        "Completed": "#2f7a4e",
        "Delayed": "#b14b3f",
    }
    order = ["Planned", "In Progress", "Completed", "Delayed"]
    current_start = 0
    segments = []

    for status in order:
        count = status_counts[status]
        percentage = round((count / total_projects) * 100, 1) if total_projects else 0
        current_end = round(current_start + percentage, 1)
        segments.append(
            {
                "label": status,
                "count": count,
                "percentage": percentage,
                "color": palette[status],
                "start": current_start,
                "end": current_end,
            }
        )
        current_start = current_end

    if segments and total_projects:
        segments[-1]["end"] = 100

    return segments


def build_projects_pdf(project_rows):
    page_width = 841.89
    page_height = 595.28
    left = 40
    right = 40
    top = 40
    bottom = 40
    usable_width = page_width - left - right
    row_height = 24
    rows_per_page = 16
    col_widths = [190, 150, 95, 75, 96, 96]
    headers = ["Project Name", "Client", "Status", "Progress", "Start Date", "End Date"]

    pages = []
    page_projects = [project_rows[i : i + rows_per_page] for i in range(0, len(project_rows), rows_per_page)] or [[]]

    logo_info = load_logo_for_pdf()

    for chunk in page_projects:
        commands = []
        draw_header(commands, page_height, left, page_width - left - right)
        draw_table_header(commands, headers, col_widths, left, page_height - 132, row_height)

        y = page_height - 132 - row_height
        if chunk:
            for index, project in enumerate(chunk):
                draw_table_row(commands, project, col_widths, left, y, row_height, index)
                y -= row_height
        else:
            draw_empty_row(commands, left, y, usable_width, row_height)

        pages.append("\n".join(commands))

    return assemble_pdf_document(pages, page_width, page_height, logo_info)


def draw_header(commands, page_height, left, width):
    commands.append(pdf_fill_rect(left, page_height - 74, width, 44, (31, 77, 58)))
    commands.append(pdf_fill_rect(left, page_height - 78, width, 4, (217, 198, 163)))
    commands.append(pdf_stroke_rect(left, page_height - 74, width, 44, (21, 52, 39), 1.1))
    commands.append(pdf_image("ImLogo", left + 12, page_height - 67, 28, 28))
    commands.append(pdf_text("Antar Al Gharbiya Trading Company", left + 48, page_height - 47, 18, bold=True, color=(255, 250, 241)))
    commands.append(pdf_text("Construction Management System", left + 48, page_height - 62, 10, color=(236, 226, 200)))
    commands.append(
        pdf_text(
            f"Projects Report | Report Date: {date.today().strftime('%Y-%m-%d')}",
            left + 14,
            page_height - 92,
            10,
            color=(97, 114, 101),
        )
    )


def draw_table_header(commands, headers, widths, x, y, row_height):
    offset_x = x
    total_width = sum(widths)
    commands.append(pdf_stroke_rect(x, y, total_width, row_height, (165, 143, 104), 1.0))
    for header, width in zip(headers, widths):
        commands.append(pdf_fill_rect(offset_x, y, width, row_height, (217, 198, 163)))
        commands.append(pdf_stroke_rect(offset_x, y, width, row_height, (165, 143, 104), 0.85))
        commands.append(pdf_text(header, offset_x + 6, y + 15, 10, bold=True, color=(22, 56, 43)))
        offset_x += width


def draw_table_row(commands, project, widths, x, y, row_height, index):
    background = (255, 250, 241) if index % 2 == 0 else (247, 239, 223)
    values = [
        truncate_pdf_text(project["name"], 34),
        truncate_pdf_text(project["client_name"], 28),
        project["status"],
        f'{project["progress"]}%',
        project["start_date"],
        project["end_date"],
    ]

    offset_x = x
    for value, width in zip(values, widths):
        commands.append(pdf_fill_rect(offset_x, y, width, row_height, background))
        commands.append(pdf_stroke_rect(offset_x, y, width, row_height, (191, 170, 131), 0.7))
        commands.append(pdf_text(value, offset_x + 6, y + 15, 9, color=(31, 44, 36)))
        offset_x += width
    commands.append(pdf_stroke_rect(x, y, sum(widths), row_height, (165, 143, 104), 0.85))


def draw_empty_row(commands, x, y, width, row_height):
    commands.append(pdf_fill_rect(x, y, width, row_height, (255, 250, 241)))
    commands.append(pdf_stroke_rect(x, y, width, row_height, (165, 143, 104), 0.85))
    commands.append(pdf_text("No projects available", x + 8, y + 15, 10, color=(31, 44, 36)))


def pdf_fill_rect(x, y, width, height, color):
    r, g, b = [component / 255 for component in color]
    return f"q {r:.3f} {g:.3f} {b:.3f} rg {x:.2f} {y:.2f} {width:.2f} {height:.2f} re f Q"


def pdf_stroke_rect(x, y, width, height, color, line_width):
    r, g, b = [component / 255 for component in color]
    return f"q {line_width:.2f} w {r:.3f} {g:.3f} {b:.3f} RG {x:.2f} {y:.2f} {width:.2f} {height:.2f} re S Q"


def pdf_text(text, x, y, size, bold=False, color=(0, 0, 0)):
    font_name = "/F2" if bold else "/F1"
    r, g, b = [component / 255 for component in color]
    escaped = escape_pdf_text(text)
    return f"BT {r:.3f} {g:.3f} {b:.3f} rg {font_name} {size} Tf 1 0 0 1 {x:.2f} {y:.2f} Tm ({escaped}) Tj ET"


def pdf_image(name, x, y, width, height):
    return f"q {width:.2f} 0 0 {height:.2f} {x:.2f} {y:.2f} cm /{name} Do Q"


def escape_pdf_text(text):
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def truncate_pdf_text(value, max_length):
    return value if len(value) <= max_length else f"{value[: max_length - 3]}..."


def assemble_pdf_document(page_commands, page_width, page_height, logo_info):
    objects = []

    def add_object(content):
        objects.append(content)
        return len(objects)

    font_regular_id = add_object("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    font_bold_id = add_object("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>")
    image_id = add_object(build_image_object(logo_info))

    page_ids = []

    for commands in page_commands:
        stream = commands.encode("latin-1", errors="replace")
        content_id = add_object(f"<< /Length {len(stream)} >>\nstream\n{stream.decode('latin-1')}\nendstream")
        page_id = add_object(
            "<< /Type /Page /Parent {parent} 0 R /MediaBox [0 0 "
            f"{page_width:.2f} {page_height:.2f}] /Resources << /Font << /F1 {font_regular_id} 0 R /F2 {font_bold_id} 0 R >> "
            f"/XObject << /ImLogo {image_id} 0 R >> >> "
            f"/Contents {content_id} 0 R >>"
        )
        page_ids.append(page_id)

    kids = " ".join(f"{page_id} 0 R" for page_id in page_ids)
    pages_root_id = add_object(f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>")
    catalog_id = add_object(f"<< /Type /Catalog /Pages {pages_root_id} 0 R >>")

    # Replace page parent placeholder now that pages root id exists.
    for page_id in page_ids:
        objects[page_id - 1] = objects[page_id - 1].replace("{parent}", str(pages_root_id))

    pdf_parts = [b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n"]
    offsets = [0]

    for index, content in enumerate(objects, start=1):
        offsets.append(sum(len(part) for part in pdf_parts))
        obj_bytes = f"{index} 0 obj\n{content}\nendobj\n".encode("latin-1")
        pdf_parts.append(obj_bytes)

    xref_offset = sum(len(part) for part in pdf_parts)
    xref_entries = ["0000000000 65535 f "]
    xref_entries.extend(f"{offset:010d} 00000 n " for offset in offsets[1:])
    xref = "xref\n0 {count}\n{entries}\n".format(
        count=len(objects) + 1,
        entries="\n".join(xref_entries),
    ).encode("latin-1")
    trailer = (
        f"trailer\n<< /Size {len(objects) + 1} /Root {catalog_id} 0 R >>\nstartxref\n{xref_offset}\n%%EOF"
    ).encode("latin-1")

    return b"".join(pdf_parts + [xref, trailer])


def load_logo_for_pdf():
    logo_path = Path(__file__).resolve().parent / "static" / "images" / "logo.png"
    data = logo_path.read_bytes()
    width, height = get_jpeg_size(data)
    return {"data": data, "width": width, "height": height}


def get_jpeg_size(data):
    if data[:2] != b"\xff\xd8":
        raise ValueError("Unsupported logo format for PDF export.")

    position = 2
    while position < len(data):
        while position < len(data) and data[position] == 0xFF:
            position += 1
        if position >= len(data):
            break
        marker = data[position]
        position += 1

        if marker in {0xD8, 0xD9}:
            continue

        segment_length = struct.unpack(">H", data[position : position + 2])[0]
        if marker in {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}:
            height = struct.unpack(">H", data[position + 3 : position + 5])[0]
            width = struct.unpack(">H", data[position + 5 : position + 7])[0]
            return width, height
        position += segment_length

    raise ValueError("Unable to read logo dimensions.")


def build_image_object(logo_info):
    image_bytes = logo_info["data"].decode("latin-1")
    return (
        f"<< /Type /XObject /Subtype /Image /Width {logo_info['width']} /Height {logo_info['height']} "
        "/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode "
        f"/Length {len(logo_info['data'])} >>\nstream\n{image_bytes}\nendstream"
    )


def import_pipeline_from_excel(file_path):
    rows = read_xlsx_sheet(file_path)
    if not rows:
        return 0

    header_index, headers = find_header_row(rows)
    if headers is None:
        raise ValueError("Could not find a usable header row in the first sheet of the uploaded Excel file.")

    header_map = build_header_map(headers)
    inserted_count = 0

    for row_number, row in enumerate(rows[header_index + 1 :], start=header_index + 2):
        row_values = normalize_row_length(row, len(headers))
        if is_empty_row(row_values):
            continue

        try:
            record = build_pipeline_record_from_row(row_values, header_map)
            if record is None:
                print(f"Skipping row {row_number}: {row_values!r} | row is empty")
                continue

            db.session.add(record)
            inserted_count += 1
        except Exception as exc:
            print(f"Skipping row {row_number}: {row_values!r} | {exc}")
            continue

    return inserted_count


def read_xlsx_sheet(file_path):
    namespace = {
        "main": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
        "rel": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
        "pkgrel": "http://schemas.openxmlformats.org/package/2006/relationships",
    }

    with zipfile.ZipFile(file_path) as workbook_zip:
        shared_strings = read_shared_strings(workbook_zip, namespace)

        workbook_root = ET.fromstring(workbook_zip.read("xl/workbook.xml"))
        workbook_rels = ET.fromstring(workbook_zip.read("xl/_rels/workbook.xml.rels"))
        relationship_map = {
            rel.attrib["Id"]: rel.attrib["Target"]
            for rel in workbook_rels.findall("pkgrel:Relationship", namespace)
        }

        first_sheet = workbook_root.find("main:sheets/main:sheet", namespace)
        if first_sheet is None:
            raise ValueError("The uploaded Excel file does not contain any worksheets.")

        sheet_target = relationship_map.get(first_sheet.attrib.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"))
        if not sheet_target:
            raise ValueError("The first worksheet in the uploaded Excel file could not be read.")

        sheet_path = f"xl/{sheet_target}"
        sheet_root = ET.fromstring(workbook_zip.read(sheet_path))
        return extract_sheet_rows(sheet_root, shared_strings, namespace)


def read_shared_strings(workbook_zip, namespace):
    if "xl/sharedStrings.xml" not in workbook_zip.namelist():
        return []

    shared_root = ET.fromstring(workbook_zip.read("xl/sharedStrings.xml"))
    strings = []
    for item in shared_root.findall("main:si", namespace):
        text_parts = [node.text or "" for node in item.findall(".//main:t", namespace)]
        strings.append("".join(text_parts))
    return strings


def extract_sheet_rows(sheet_root, shared_strings, namespace):
    rows = []
    for row in sheet_root.findall(".//main:sheetData/main:row", namespace):
        values = {}
        max_index = -1
        for cell in row.findall("main:c", namespace):
            cell_ref = cell.attrib.get("r", "")
            column_index = column_reference_to_index(cell_ref)
            max_index = max(max_index, column_index)
            values[column_index] = read_cell_value(cell, shared_strings, namespace)

        if max_index == -1:
            rows.append([])
            continue

        rows.append([values.get(index, "") for index in range(max_index + 1)])
    return rows


def read_cell_value(cell, shared_strings, namespace):
    cell_type = cell.attrib.get("t")
    if cell_type == "inlineStr":
        return "".join(node.text or "" for node in cell.findall(".//main:t", namespace)).strip()

    value_node = cell.find("main:v", namespace)
    if value_node is None or value_node.text is None:
        return ""

    raw_value = value_node.text.strip()
    if cell_type == "s":
        return shared_strings[int(raw_value)] if raw_value else ""
    return raw_value


def column_reference_to_index(cell_reference):
    letters = "".join(character for character in cell_reference if character.isalpha())
    index = 0
    for character in letters:
        index = index * 26 + (ord(character.upper()) - ord("A") + 1)
    return max(0, index - 1)


def find_header_row(rows):
    for index, row in enumerate(rows):
        normalized = [normalize_header(value) for value in row]
        if any(value in normalized for value in {"project name", "record name", "client", "company", "status"}):
            return index, row
    return None, None


def build_header_map(headers):
    normalized_headers = {normalize_header(value): position for position, value in enumerate(headers)}

    def locate(*candidates):
        for candidate in candidates:
            if candidate in normalized_headers:
                return normalized_headers[candidate]
        return None

    # Only map columns that correspond to fields we actually support importing.
    # Any extra Excel columns are intentionally ignored.
    return {
        "name": locate("project name", "record name", "name", "project"),
        "client": locate("client", "client name", "company", "client company"),
        "company_name": locate("company name", "company", "account name"),
        "client_name": locate("client name", "contact name", "client"),
        "phone": locate("phone", "phone number", "mobile"),
        "email": locate("email", "email address"),
        "consultant": locate("consultant", "consultant name"),
        "location": locate("location", "project location", "site", "site location"),
        "project_type": locate("project type", "type", "project category"),
        "year": locate("year", "project year"),
        "project_code": locate("project code", "code", "reference code"),
        "sequence_number": locate("sequence number", "sequence", "seq no", "serial number"),
        "stage": locate("status", "pipeline status", "stage", "approval status"),
        "project_status": locate("project status", "construction status"),
        "progress": locate("progress", "progress %", "progress percentage"),
        "start_date": locate("start date", "start"),
        "end_date": locate("end date", "finish date", "completion date"),
        "follow_up_date": locate("follow up date", "follow-up date", "next follow up", "next follow-up"),
        "description": locate("description", "remarks", "notes"),
        "notes": locate("internal notes", "pipeline notes", "follow up notes"),
        "budget": locate("budget", "amount", "value"),
    }


def build_pipeline_record_from_row(row, header_map):
    # Unknown Excel columns are ignored because we only read values for mapped model fields.
    name = get_row_value(row, header_map["name"])
    client_value = get_row_value(row, header_map["client"])
    company_name = get_row_value(row, header_map["company_name"])
    client_name = get_row_value(row, header_map["client_name"])
    phone = normalize_phone_value(get_row_value(row, header_map["phone"]))
    email = get_row_value(row, header_map["email"])
    consultant = get_row_value(row, header_map["consultant"])
    location = get_row_value(row, header_map["location"])
    project_type = get_row_value(row, header_map["project_type"])
    year = parse_optional_int(get_row_value(row, header_map["year"]))
    imported_project_code = get_row_value(row, header_map["project_code"])
    imported_sequence_number = parse_optional_int(get_row_value(row, header_map["sequence_number"]))
    stage_value = get_row_value(row, header_map["stage"])
    project_status_value = get_row_value(row, header_map["project_status"])
    description = get_row_value(row, header_map["description"])
    notes = get_row_value(row, header_map["notes"])
    budget = parse_optional_float(get_row_value(row, header_map["budget"]))
    progress = parse_progress_value(get_row_value(row, header_map["progress"]))
    start_date = parse_excel_date(get_row_value(row, header_map["start_date"]))
    end_date = parse_excel_date(get_row_value(row, header_map["end_date"]))
    follow_up_date = parse_excel_date(get_row_value(row, header_map["follow_up_date"]))

    if not any([
        name,
        client_value,
        company_name,
        client_name,
        phone,
        email,
        consultant,
        location,
        project_type,
        year is not None,
        imported_project_code,
        imported_sequence_number is not None,
        stage_value,
        project_status_value,
        description,
        notes,
        budget is not None,
        progress not in (None, 0),
        start_date is not None,
        end_date is not None,
        follow_up_date is not None,
    ]):
        return None

    client = find_or_create_client(client_value or "Imported Client")
    stage = map_pipeline_stage(stage_value)
    project_status = map_project_status(project_status_value or stage_value)
    normalized_location = normalize_import_code_part(location, "na")
    normalized_project_type = normalize_import_code_part(project_type, "gen")
    project_year = year or date.today().year
    record_name = name or company_name or client_name or f"Pipeline Record {client.id}"

    if imported_project_code:
        sequence_number = extract_sequence_number_from_project_code(imported_project_code)
        if sequence_number is None:
            sequence_number = imported_sequence_number or get_next_import_sequence_number()
        project_code = imported_project_code
    else:
        sequence_number = imported_sequence_number or get_next_import_sequence_number()
        project_code = build_import_project_code(
            sequence_number,
            normalized_location,
            project_year,
            normalized_project_type,
        )

    return PipelineRecord(
        created_by_id=current_user.id,
        client_id=client.id,
        name=record_name,
        company_name=company_name or client.company,
        client_name=client_name or client.name,
        phone=phone,
        email=email,
        consultant=consultant,
        location=normalized_location,
        project_type=normalized_project_type,
        year=project_year,
        project_code=project_code,
        sequence_number=sequence_number,
        start_date=start_date,
        end_date=end_date,
        follow_up_date=follow_up_date,
        progress=progress,
        project_status=project_status,
        stage=stage,
        description=description,
        notes=notes,
        budget=budget,
    )


def find_or_create_client(value):
    normalized_value = value.strip()
    client = apply_role_scope(Client.query, Client).filter_by(company=normalized_value).first()
    if client:
        return client

    slug = re.sub(r"[^a-z0-9]+", "-", normalized_value.lower()).strip("-") or "client"
    client = Client(
        created_by_id=current_user.id,
        name=normalized_value,
        company=normalized_value,
        email=f"{slug}@import.local",
        phone="",
        status="Active",
        notes="Imported from Excel sheet ATC PIPELINE.",
    )
    db.session.add(client)
    db.session.flush()
    return client


def map_pipeline_stage(value):
    normalized = normalize_header(value)
    if normalized == "lead":
        return "Lead"
    if normalized == "tender":
        return "Tender"
    if normalized == "submitted":
        return "Submitted"
    if normalized == "negotiation":
        return "Negotiation"
    if normalized in {"awarded", "approved", "converted"}:
        return "Awarded"
    if normalized in {"lost", "rejected"}:
        return "Lost"
    return "Lead"


def map_project_status(value):
    normalized = normalize_header(value)
    if normalized in {"in progress", "in-progress"}:
        return "In Progress"
    if normalized == "completed":
        return "Completed"
    if normalized == "delayed":
        return "Delayed"
    return "Planned"


def parse_progress_value(value):
    if value in ("", None):
        return 0
    cleaned = str(value).replace("%", "").strip()
    return max(0, min(100, int(float(cleaned))))


def parse_excel_date(value):
    if value in ("", None):
        return None

    if isinstance(value, date):
        return value

    text = str(value).strip()
    if not text:
        return None

    if re.fullmatch(r"\d+(\.\d+)?", text):
        serial = int(float(text))
        if serial > 59:
            return date(1899, 12, 30) + timedelta(days=serial)

    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%d-%m-%Y", "%m-%d-%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def parse_optional_float(value):
    if value in ("", None):
        return None
    try:
        return float(str(value).replace(",", "").strip())
    except ValueError:
        return None


def parse_optional_int(value):
    if value in ("", None):
        return None
    try:
        return int(float(str(value).replace(",", "").strip()))
    except ValueError:
        return None


def get_next_import_sequence_number():
    max_sequence = db.session.query(func.max(PipelineRecord.sequence_number)).scalar() or 0
    return max_sequence + 1


def extract_sequence_number_from_project_code(project_code):
    match = re.match(r"^PR(\d{4,})", str(project_code).strip(), re.IGNORECASE)
    if not match:
        return None
    return int(match.group(1))


def normalize_import_code_part(value, fallback):
    cleaned = re.sub(r"[^A-Za-z0-9]+", "", str(value or "").strip())
    return (cleaned or fallback).lower()


def build_import_project_code(sequence_number, location, year, project_type):
    return f"PR{sequence_number:04d}{location.upper()}{year}{project_type.upper()}"


def normalize_row_length(row, target_length):
    return row + [""] * (target_length - len(row))


def is_empty_row(row):
    return not any(str(cell).strip() for cell in row)


def get_row_value(row, index):
    if index is None or index >= len(row):
        return ""
    value = row[index]
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def normalize_header(value):
    return re.sub(r"\s+", " ", str(value or "").strip().lower())


def normalize_phone_value(value):
    text = str(value or "").strip()
    if not text:
        return ""
    if re.fullmatch(r"\d+\.0", text):
        return text[:-2]
    return text
