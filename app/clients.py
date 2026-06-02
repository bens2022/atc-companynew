from pathlib import Path

from flask import (
    Blueprint,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    url_for,
)
from flask_login import current_user, login_required
from sqlalchemy import or_

from .extensions import db
from .models import Client, Project, ProjectFile, ProjectReport
from .utils import (
    admin_required,
    apply_role_scope,
    get_scoped_record_or_404,
    parse_date,
    parse_progress,
    save_uploaded_file,
    validate_project_dates,
)


clients_bp = Blueprint("clients", __name__, url_prefix="/clients")
PROJECT_STATUSES = ["Planned", "In Progress", "Completed", "Delayed"]


@clients_bp.route("/")
@login_required
@admin_required
def list_clients():
    query = request.args.get("q", "").strip()
    clients_query = apply_role_scope(Client.query, Client).order_by(Client.created_at.desc())
    if query:
        like_query = f"%{query}%"
        clients_query = clients_query.filter(
            or_(
                Client.name.ilike(like_query),
                Client.company.ilike(like_query),
                Client.email.ilike(like_query),
            )
        )

    clients = clients_query.all()
    return render_template("clients/list.html", clients=clients, query=query)


@clients_bp.route("/new", methods=["GET", "POST"])
@login_required
@admin_required
def create_client():
    if request.method == "POST":
        client = Client(
            created_by_id=current_user.id,
            name=request.form.get("name", "").strip(),
            company=request.form.get("company", "").strip(),
            email=request.form.get("email", "").strip(),
            phone=request.form.get("phone", "").strip(),
            sales_responsible=request.form.get("sales_responsible", "").strip(),
            executive_manager=request.form.get("executive_manager", "").strip(),
            status=request.form.get("status", "Active").strip(),
            notes=request.form.get("notes", "").strip(),
        )
        db.session.add(client)
        db.session.commit()
        flash("Client created successfully.", "success")
        return redirect(url_for("clients.client_detail", client_id=client.id))

    return render_template("clients/form.html", client=None)


@clients_bp.route("/quick-create", methods=["POST"])
@login_required
@admin_required
def quick_create_client():
    name = request.form.get("name", "").strip()
    company = request.form.get("company", "").strip()
    email = request.form.get("email", "").strip()
    phone = request.form.get("phone", "").strip()
    sales_responsible = request.form.get("sales_responsible", "").strip()
    executive_manager = request.form.get("executive_manager", "").strip()
    notes = request.form.get("notes", "").strip()

    if not name:
        return jsonify({"ok": False, "message": "Client name is required."}), 400
    if not company:
        return jsonify({"ok": False, "message": "Company name is required."}), 400
    if not email:
        return jsonify({"ok": False, "message": "Email is required."}), 400

    existing_client = Client.query.filter_by(company=company).first()
    if existing_client:
        return jsonify({"ok": False, "message": "A client with this company name already exists."}), 400

    client = Client(
        created_by_id=current_user.id,
        name=name,
        company=company,
        email=email,
        phone=phone,
        sales_responsible=sales_responsible,
        executive_manager=executive_manager,
        status="Active",
        notes=notes,
    )
    db.session.add(client)
    db.session.commit()

    return jsonify(
        {
            "ok": True,
            "client": {
                "id": client.id,
                "name": client.name,
                "company": client.company,
            },
            "message": "Client created successfully.",
        }
    )


@clients_bp.route("/<int:client_id>")
@login_required
@admin_required
def client_detail(client_id):
    client = get_scoped_record_or_404(Client, client_id)
    projects = apply_role_scope(Project.query, Project).filter(Project.client_id == client.id).order_by(Project.created_at.desc()).all()
    return render_template("clients/detail.html", client=client, projects=projects, project_statuses=PROJECT_STATUSES)


@clients_bp.route("/<int:client_id>/edit", methods=["GET", "POST"])
@login_required
@admin_required
def edit_client(client_id):
    client = get_scoped_record_or_404(Client, client_id)

    if request.method == "POST":
        client.name = request.form.get("name", "").strip()
        client.company = request.form.get("company", "").strip()
        client.email = request.form.get("email", "").strip()
        client.phone = request.form.get("phone", "").strip()
        client.sales_responsible = request.form.get("sales_responsible", "").strip()
        client.executive_manager = request.form.get("executive_manager", "").strip()
        client.status = request.form.get("status", "Active").strip()
        client.notes = request.form.get("notes", "").strip()
        db.session.commit()
        flash("Client updated successfully.", "success")
        return redirect(url_for("clients.client_detail", client_id=client.id))

    return render_template("clients/form.html", client=client)


@clients_bp.route("/<int:client_id>/delete", methods=["POST"])
@login_required
@admin_required
def delete_client(client_id):
    client = get_scoped_record_or_404(Client, client_id)
    db.session.delete(client)
    db.session.commit()
    flash("Client deleted.", "info")
    return redirect(url_for("clients.list_clients"))


@clients_bp.route("/convert_client/<int:id>", methods=["POST"])
@login_required
@admin_required
def convert_client(id):
    client = get_scoped_record_or_404(Client, id)

    if client.status == "Converted":
        flash("This client has already been converted.", "warning")
        return redirect(url_for("clients.list_clients"))

    project = Project(
        created_by_id=current_user.id,
        client=client,
        name=f"{client.company} Project",
        location="",
        progress=0,
        description=client.notes or f"Project created from client record {client.company}.",
        status="Planned",
        deadline=None,
        budget=None,
    )
    db.session.add(project)

    client.status = "Converted"
    db.session.commit()
    flash("Client converted to project successfully.", "success")
    return redirect(url_for("projects.project_detail", project_id=project.id))


@clients_bp.route("/<int:client_id>/projects/new", methods=["POST"])
@login_required
@admin_required
def create_project(client_id):
    client = get_scoped_record_or_404(Client, client_id)
    start_date_value = request.form.get("start_date", "").strip() or None
    end_date_value = request.form.get("end_date", "").strip() or None
    budget_value = request.form.get("budget", "").strip() or None
    start_date = parse_date(start_date_value)
    end_date = parse_date(end_date_value)

    try:
        progress = parse_progress(request.form.get("progress", "").strip())
        validate_project_dates(start_date, end_date)
    except ValueError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("clients.client_detail", client_id=client.id))

    project = Project(
        created_by_id=current_user.id,
        client=client,
        name=request.form.get("name", "").strip(),
        location=request.form.get("location", "").strip(),
        start_date=start_date,
        end_date=end_date,
        progress=progress,
        description=request.form.get("description", "").strip(),
        status=request.form.get("status", "Planned").strip(),
        deadline=end_date,
        budget=float(budget_value) if budget_value else None,
    )
    db.session.add(project)
    db.session.commit()
    flash("Project added successfully.", "success")
    return redirect(url_for("clients.client_detail", client_id=client.id))


@clients_bp.route("/projects/<int:project_id>/edit", methods=["POST"])
@login_required
@admin_required
def edit_project(project_id):
    project = get_scoped_record_or_404(Project, project_id)
    start_date_value = request.form.get("start_date", "").strip() or None
    end_date_value = request.form.get("end_date", "").strip() or None
    budget_value = request.form.get("budget", "").strip() or None
    start_date = parse_date(start_date_value)
    end_date = parse_date(end_date_value)

    try:
        progress = parse_progress(request.form.get("progress", "").strip())
        validate_project_dates(start_date, end_date)
    except ValueError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("clients.client_detail", client_id=project.client_id))

    project.name = request.form.get("name", "").strip()
    project.location = request.form.get("location", "").strip()
    project.start_date = start_date
    project.end_date = end_date
    project.progress = progress
    project.description = request.form.get("description", "").strip()
    project.status = request.form.get("status", "Planned").strip()
    project.deadline = end_date
    project.budget = float(budget_value) if budget_value else None
    db.session.commit()
    flash("Project updated.", "success")
    return redirect(url_for("clients.client_detail", client_id=project.client_id))


@clients_bp.route("/projects/<int:project_id>/delete", methods=["POST"])
@login_required
@admin_required
def delete_project(project_id):
    project = get_scoped_record_or_404(Project, project_id)
    client_id = project.client_id
    db.session.delete(project)
    db.session.commit()
    flash("Project deleted.", "info")
    return redirect(url_for("clients.client_detail", client_id=client_id))


@clients_bp.route("/projects/<int:project_id>/files", methods=["POST"])
@login_required
@admin_required
def upload_project_file(project_id):
    project = get_scoped_record_or_404(Project, project_id)
    uploaded_file = request.files.get("file")
    stored_name, original_name = save_uploaded_file(uploaded_file, f"projects/{project.id}/files")

    if not stored_name:
        flash("Select a file to upload.", "warning")
        return redirect(url_for("clients.client_detail", client_id=project.client_id))

    record = ProjectFile(
        project=project,
        title=request.form.get("title", "").strip() or original_name,
        stored_name=stored_name,
        original_name=original_name,
    )
    db.session.add(record)
    db.session.commit()
    flash("File uploaded.", "success")
    return redirect(url_for("clients.client_detail", client_id=project.client_id))


@clients_bp.route("/files/<int:file_id>/download")
@login_required
@admin_required
def download_project_file(file_id):
    project_file = ProjectFile.query.get_or_404(file_id)
    get_scoped_record_or_404(Project, project_file.project_id)
    directory = current_app.config["UPLOAD_FOLDER"] / f"projects/{project_file.project_id}/files"
    return send_from_directory(
        directory,
        project_file.stored_name,
        as_attachment=True,
        download_name=project_file.original_name,
    )


@clients_bp.route("/files/<int:file_id>/delete", methods=["POST"])
@login_required
@admin_required
def delete_project_file(file_id):
    project_file = ProjectFile.query.get_or_404(file_id)
    get_scoped_record_or_404(Project, project_file.project_id)
    client_id = project_file.project.client_id
    file_path = current_app.config["UPLOAD_FOLDER"] / f"projects/{project_file.project_id}/files" / project_file.stored_name
    if Path(file_path).exists():
        Path(file_path).unlink()
    db.session.delete(project_file)
    db.session.commit()
    flash("File removed.", "info")
    return redirect(url_for("clients.client_detail", client_id=client_id))


@clients_bp.route("/projects/<int:project_id>/reports", methods=["POST"])
@login_required
@admin_required
def create_project_report(project_id):
    project = get_scoped_record_or_404(Project, project_id)
    uploaded_file = request.files.get("report_file")
    stored_name, original_name = save_uploaded_file(uploaded_file, f"projects/{project.id}/reports")

    report = ProjectReport(
        project=project,
        title=request.form.get("title", "").strip(),
        summary=request.form.get("summary", "").strip(),
        stored_name=stored_name,
        original_name=original_name,
    )
    db.session.add(report)
    db.session.commit()
    flash("Report added.", "success")
    return redirect(url_for("clients.client_detail", client_id=project.client_id))


@clients_bp.route("/reports/<int:report_id>/download")
@login_required
@admin_required
def download_project_report(report_id):
    report = ProjectReport.query.get_or_404(report_id)
    get_scoped_record_or_404(Project, report.project_id)
    if not report.stored_name:
        flash("This report has no attachment.", "warning")
        return redirect(url_for("clients.client_detail", client_id=report.project.client_id))

    directory = current_app.config["UPLOAD_FOLDER"] / f"projects/{report.project_id}/reports"
    return send_from_directory(
        directory,
        report.stored_name,
        as_attachment=True,
        download_name=report.original_name,
    )


@clients_bp.route("/reports/<int:report_id>/delete", methods=["POST"])
@login_required
@admin_required
def delete_project_report(report_id):
    report = ProjectReport.query.get_or_404(report_id)
    get_scoped_record_or_404(Project, report.project_id)
    client_id = report.project.client_id
    if report.stored_name:
        file_path = current_app.config["UPLOAD_FOLDER"] / f"projects/{report.project_id}/reports" / report.stored_name
        if Path(file_path).exists():
            Path(file_path).unlink()
    db.session.delete(report)
    db.session.commit()
    flash("Report deleted.", "info")
    return redirect(url_for("clients.client_detail", client_id=client_id))
