import os
import sqlite3
from pathlib import Path

from flask import Flask, abort, current_app, flash, g, redirect, render_template, request, url_for
from flask_wtf.csrf import CSRFProtect
import psycopg
from psycopg.rows import dict_row


TASK_STATUSES = ("Start", "In progress")
FILTERS = ("all", "active", "completed")
csrf = CSRFProtect()


def create_app(test_config=None):
    app = Flask(
        __name__,
        static_folder="public/static",
        static_url_path="/static",
    )
    configured_secret = os.environ.get("SECRET_KEY")
    is_hosted = bool(os.environ.get("WEBSITE_SITE_NAME") or os.environ.get("VERCEL"))
    if (
        not configured_secret
        and is_hosted
        and not (test_config and test_config.get("SECRET_KEY"))
    ):
        raise RuntimeError("Set the SECRET_KEY environment variable before starting in production.")

    database_url = os.environ.get("DATABASE_URL")
    if (
        os.environ.get("VERCEL")
        and os.environ.get("VERCEL_ENV") == "production"
        and not database_url
    ):
        raise RuntimeError(
            "Set DATABASE_URL to a managed PostgreSQL database for Vercel production."
        )

    default_database = (
        "/tmp/tasks.sqlite3"
        if os.environ.get("VERCEL")
        else str(Path(app.instance_path) / "tasks.sqlite3")
    )
    app.config.from_mapping(
        SECRET_KEY=configured_secret or "change-this-secret-key",
        DATABASE_URL=database_url,
        DATABASE=os.environ.get("DATABASE_PATH", default_database),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=is_hosted,
    )
    if test_config:
        app.config.update(test_config)

    Path(app.config["DATABASE"]).parent.mkdir(parents=True, exist_ok=True)
    initialize_database(app)
    csrf.init_app(app)

    @app.teardown_appcontext
    def close_database(_error=None):
        database = g.pop("database", None)
        if database is not None:
            database.close()

    @app.get("/")
    def index():
        selected_filter = request.args.get("filter", "all")
        if selected_filter not in FILTERS:
            abort(400, description="Filter must be all, active, or completed.")

        if selected_filter == "active":
            tasks = execute_query(
                "SELECT * FROM tasks WHERE status != 'Completed' ORDER BY id DESC"
            ).fetchall()
        elif selected_filter == "completed":
            tasks = execute_query(
                "SELECT * FROM tasks WHERE status = 'Completed' ORDER BY id DESC"
            ).fetchall()
        else:
            tasks = execute_query(
                "SELECT * FROM tasks ORDER BY id DESC"
            ).fetchall()

        counts = execute_query(
            """SELECT COUNT(*) AS total,
                      SUM(CASE WHEN status = 'Completed' THEN 1 ELSE 0 END) AS completed
               FROM tasks"""
        ).fetchone()
        return render_template(
            "index.html",
            tasks=tasks,
            selected_filter=selected_filter,
            total_count=counts["total"],
            completed_count=counts["completed"] or 0,
            task_statuses=TASK_STATUSES,
        )

    @app.post("/tasks")
    def add_task():
        title, description, status = read_task_form()
        error = validate_task(title, description, status)
        if error:
            flash(error, "error")
            return redirect(url_for("index"))

        database = get_database()
        execute_query(
            "INSERT INTO tasks (title, description, status) VALUES (?, ?, ?)",
            (title, description, status),
        )
        database.commit()
        flash("Task added.", "success")
        return redirect(url_for("index"))

    @app.route("/tasks/<int:task_id>/edit", methods=("GET", "POST"))
    def edit_task(task_id):
        task = get_task(task_id)
        if request.method == "POST":
            title, description, status = read_task_form()
            error = validate_task(title, description, status, allow_completed=True)
            if error:
                flash(error, "error")
                return redirect(url_for("edit_task", task_id=task_id))

            execute_query(
                "UPDATE tasks SET title = ?, description = ?, status = ? WHERE id = ?",
                (title, description, status, task_id),
            )
            get_database().commit()
            flash("Task updated.", "success")
            return redirect(url_for("index"))

        return render_template("edit.html", task=task, task_statuses=TASK_STATUSES)

    @app.post("/tasks/<int:task_id>/toggle")
    def toggle_task(task_id):
        task = get_task(task_id)
        new_status = "Start" if task["status"] == "Completed" else "Completed"
        database = get_database()
        execute_query(
            "UPDATE tasks SET status = ? WHERE id = ?", (new_status, task_id)
        )
        database.commit()
        flash("Task marked as " + new_status.lower() + ".", "success")
        return redirect(url_for("index"))

    @app.post("/tasks/<int:task_id>/delete")
    def delete_task(task_id):
        get_task(task_id)
        database = get_database()
        execute_query("DELETE FROM tasks WHERE id = ?", (task_id,))
        database.commit()
        flash("Task deleted.", "success")
        return redirect(url_for("index"))

    return app


def get_database():
    if "database" not in g:
        database_url = current_app.config["DATABASE_URL"]
        if database_url:
            if database_url.startswith("postgres://"):
                database_url = "postgresql://" + database_url[len("postgres://"):]
            g.database = psycopg.connect(database_url, row_factory=dict_row)
        else:
            g.database = sqlite3.connect(current_app.config["DATABASE"])
            g.database.row_factory = sqlite3.Row
    return g.database


def execute_query(statement, parameters=()):
    if current_app.config["DATABASE_URL"]:
        statement = statement.replace("?", "%s")
    return get_database().execute(statement, parameters)


def initialize_database(app):
    if app.config["DATABASE_URL"]:
        database_url = app.config["DATABASE_URL"]
        if database_url.startswith("postgres://"):
            database_url = "postgresql://" + database_url[len("postgres://"):]
        database = psycopg.connect(database_url)
        create_statement = """CREATE TABLE IF NOT EXISTS tasks (
                                  id BIGSERIAL PRIMARY KEY,
                                  title TEXT NOT NULL,
                                  description TEXT NOT NULL DEFAULT '',
                                  status TEXT NOT NULL CHECK (status IN ('Start', 'In progress', 'Completed')),
                                  created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
                              )"""
    else:
        database = sqlite3.connect(app.config["DATABASE"])
        create_statement = """CREATE TABLE IF NOT EXISTS tasks (
                                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                                  title TEXT NOT NULL,
                                  description TEXT NOT NULL DEFAULT '',
                                  status TEXT NOT NULL CHECK (status IN ('Start', 'In progress', 'Completed')),
                                  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                              )"""
    try:
        database.execute(create_statement)
        database.commit()
    finally:
        database.close()


def get_task(task_id):
    task = execute_query(
        "SELECT * FROM tasks WHERE id = ?", (task_id,)
    ).fetchone()
    if task is None:
        abort(404)
    return task


def read_task_form():
    return (
        request.form.get("title", "").strip(),
        request.form.get("description", "").strip(),
        request.form.get("status", "Start").strip(),
    )


def validate_task(title, description, status, allow_completed=False):
    if not title:
        return "A task title is required."
    if len(title) > 120:
        return "Task titles must be 120 characters or fewer."
    if len(description) > 500:
        return "Descriptions must be 500 characters or fewer."
    valid_statuses = TASK_STATUSES + (("Completed",) if allow_completed else ())
    if status not in valid_statuses:
        return "Choose a valid task status."
    return None


app = create_app()


if __name__ == "__main__":
    app.run(debug=True)
