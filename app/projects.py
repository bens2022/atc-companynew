from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import or_

from .extensions import db
from .models import Client, Project
from .utils import admin_required, apply_role_scope, get_scoped_record_or_404, parse_date, parse_progress, validate_project_dates


PROJECT_STATUSES = ["Planned", "In Progress", "Completed", "Delayed"]

projects_bp = Blueprint("projects", __name__, url_prefix="/projects")


@projects_bp.route("/")
@login_required
@admin_required
def list_projects():
    query = request.args.get("q", "").strip()
    status = request.args.get("status", "").strip()

    projects_query = apply_role_scope(Project.query, Project).order_by(Project.created_at.desc())

    if query:
        like_query = f"%{query}%"
        projects_query = projects_query.join(Client).filter(
            or_(
                Project.name.ilike(like_query),
                Project.location.ilike(like_query),
                Client.name.ilike(like_query),
                Client.company.ilike(like_query),
            )
        )

    if status:
        projects_query = projects_query.filter(Project.status == status)

    projects = projects_query.all()
    return render_template(
        "projects/list.html",
        projects=projects,
        query=query,
        selected_status=status,
        statuses=PROJECT_STATUSES,
    )


@projects_bp.route("/new", methods=["GET", "POST"])
@login_required
@admin_required
def create_project_page():
    clients = apply_role_scope(Client.query, Client).order_by(Client.name.asc()).all()

    if request.method == "POST":
        start_date = parse_date(request.form.get("start_date", "").strip())
        end_date = parse_date(request.form.get("end_date", "").strip())
        budget_raw = request.form.get("budget", "").strip()

        try:
            progress = parse_progress(request.form.get("progress", "").strip())
            validate_project_dates(start_date, end_date)
        except ValueError as exc:
            flash(str(exc), "danger")
            draft_project = build_project_from_form(request.form, start_date, end_date)
            return render_template(
                "projects/form.html",
                project=draft_project,
                clients=clients,
                statuses=PROJECT_STATUSES,
            )

        client = get_scoped_record_or_404(Client, int(request.form.get("client_id")))
        project = Project(
            created_by_id=current_user.id,
            client_id=client.id,
            name=request.form.get("name", "").strip(),
            location=request.form.get("location", "").strip(),
            start_date=start_date,
            end_date=end_date,
            progress=progress,
            status=request.form.get("status", "Planned").strip(),
            description=request.form.get("description", "").strip(),
            deadline=end_date,
            budget=float(budget_raw) if budget_raw else None,
        )
        db.session.add(project)
        db.session.commit()
        flash("Construction project created successfully.", "success")
        return redirect(url_for("projects.project_detail", project_id=project.id))

    return render_template(
        "projects/form.html",
        project=None,
        clients=clients,
        statuses=PROJECT_STATUSES,
    )


@projects_bp.route("/<int:project_id>")
@login_required
@admin_required
def project_detail(project_id):
    project = get_scoped_record_or_404(Project, project_id)
    return render_template("projects/detail.html", project=project)


@projects_bp.route("/<int:project_id>/edit", methods=["GET", "POST"])
@login_required
@admin_required
def edit_project_page(project_id):
    project = get_scoped_record_or_404(Project, project_id)
    clients = apply_role_scope(Client.query, Client).order_by(Client.name.asc()).all()

    if request.method == "POST":
        start_date = parse_date(request.form.get("start_date", "").strip())
        end_date = parse_date(request.form.get("end_date", "").strip())
        budget_raw = request.form.get("budget", "").strip()

        try:
            progress = parse_progress(request.form.get("progress", "").strip())
            validate_project_dates(start_date, end_date)
        except ValueError as exc:
            flash(str(exc), "danger")
            draft_project = build_project_from_form(request.form, start_date, end_date, project.id)
            return render_template(
                "projects/form.html",
                project=draft_project,
                clients=clients,
                statuses=PROJECT_STATUSES,
            )

        client = get_scoped_record_or_404(Client, int(request.form.get("client_id")))
        project.client_id = client.id
        project.name = request.form.get("name", "").strip()
        project.location = request.form.get("location", "").strip()
        project.start_date = start_date
        project.end_date = end_date
        project.progress = progress
        project.status = request.form.get("status", "Planned").strip()
        project.description = request.form.get("description", "").strip()
        project.deadline = end_date
        project.budget = float(budget_raw) if budget_raw else None
        db.session.commit()
        flash("Construction project updated.", "success")
        return redirect(url_for("projects.project_detail", project_id=project.id))

    return render_template(
        "projects/form.html",
        project=project,
        clients=clients,
        statuses=PROJECT_STATUSES,
    )


@projects_bp.route("/<int:project_id>/delete", methods=["POST"])
@login_required
@admin_required
def delete_project_page(project_id):
    project = get_scoped_record_or_404(Project, project_id)
    db.session.delete(project)
    db.session.commit()
    flash("Construction project deleted.", "info")
    return redirect(url_for("projects.list_projects"))


def build_project_from_form(form, start_date, end_date, project_id=None):
    draft = Project(
        client_id=int(form.get("client_id")) if form.get("client_id") else None,
        name=form.get("name", "").strip(),
        location=form.get("location", "").strip(),
        start_date=start_date,
        end_date=end_date,
        progress=int(form.get("progress", "0") or 0),
        status=form.get("status", "Planned").strip(),
        description=form.get("description", "").strip(),
        deadline=end_date,
        budget=float(form.get("budget", "").strip()) if form.get("budget", "").strip() else None,
    )
    draft.id = project_id
    return draft
