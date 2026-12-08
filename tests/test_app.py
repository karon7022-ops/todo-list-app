import os
import re
import tempfile
import unittest
from unittest.mock import patch

from app import create_app, execute_query


class TodoListTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database = os.path.join(self.temp_dir.name, "test.sqlite3")
        self.app = create_app(
            {
                "TESTING": True,
                "SECRET_KEY": "test-key",
                "DATABASE": self.database,
                "WTF_CSRF_ENABLED": False,
            }
        )
        self.client = self.app.test_client()

    def tearDown(self):
        self.temp_dir.cleanup()

    def add_task(self, title="Write tests", status="Start"):
        return self.client.post(
            "/tasks",
            data={"title": title, "description": "A useful note", "status": status},
            follow_redirects=True,
        )

    def test_create_filter_toggle_and_persist(self):
        self.add_task()
        response = self.client.get("/?filter=active")
        self.assertIn(b"Write tests", response.data)
        self.assertIn(b"Start", response.data)

        response = self.client.post("/tasks/1/toggle", follow_redirects=True)
        self.assertIn(b"Completed", response.data)
        self.assertNotIn(b"Write tests", self.client.get("/?filter=active").data)
        self.assertIn(b"Write tests", self.client.get("/?filter=completed").data)

        self.client.post(
            "/tasks/1/edit",
            data={
                "title": "Write tests",
                "description": "A useful note",
                "status": "Completed",
            },
        )
        self.assertIn(b"Write tests", self.client.get("/?filter=completed").data)

        self.client.post("/tasks/1/toggle")
        self.assertIn(b"Write tests", self.client.get("/?filter=active").data)
        self.assertIn(b"Start", self.client.get("/?filter=active").data)

        new_app = create_app(
            {"TESTING": True, "SECRET_KEY": "test-key", "DATABASE": self.database}
        )
        persisted = new_app.test_client().get("/")
        self.assertIn(b"Write tests", persisted.data)
        self.assertIn(b"Start", persisted.data)

    def test_edit_delete_and_invalid_input(self):
        self.add_task()
        response = self.client.post(
            "/tasks/1/edit",
            data={
                "title": "Plan a project",
                "description": "Updated note",
                "status": "In progress",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Plan a project", response.data)
        self.assertIn(b"In progress", response.data)
        self.assertNotIn(b"Write tests", response.data)

        response = self.client.post(
            "/tasks", data={"title": "   ", "status": "Start"}, follow_redirects=True
        )
        self.assertIn(b"A task title is required.", response.data)
        self.assertEqual(self.client.get("/").data.count(b"task-card"), 1)

        response = self.client.post("/tasks/1/delete", follow_redirects=True)
        self.assertIn(b"A fresh start", response.data)

    def test_rejects_unknown_filter(self):
        self.assertEqual(self.client.get("/?filter=archived").status_code, 400)

    def test_azure_environment_uses_persistent_database_path(self):
        database_path = os.path.join(self.temp_dir.name, "persistent", "tasks.sqlite3")
        with patch.dict(
            os.environ,
            {
                "WEBSITE_SITE_NAME": "todo-demo",
                "SECRET_KEY": "azure-test-key",
                "DATABASE_PATH": database_path,
            },
        ):
            azure_app = create_app()

        self.assertEqual(azure_app.config["DATABASE"], database_path)
        self.assertTrue(os.path.isfile(database_path))

    def test_azure_requires_configured_secret_key(self):
        with patch.dict(
            os.environ, {"WEBSITE_SITE_NAME": "todo-demo"}, clear=True
        ):
            with self.assertRaisesRegex(RuntimeError, "Set the SECRET_KEY"):
                create_app({"DATABASE": self.database})

    def test_vercel_uses_configured_database_path_and_requires_secret(self):
        database_path = os.path.join(self.temp_dir.name, "vercel.sqlite3")
        with patch.dict(
            os.environ,
            {
                "VERCEL": "1",
                "SECRET_KEY": "vercel-test-key",
                "DATABASE_PATH": database_path,
            },
        ):
            vercel_app = create_app()

        self.assertEqual(vercel_app.config["DATABASE"], database_path)
        self.assertTrue(os.path.isfile(database_path))

        with patch.dict(os.environ, {"VERCEL": "1"}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "Set the SECRET_KEY"):
                create_app({"DATABASE": self.database})

    def test_vercel_production_requires_durable_database_url(self):
        with patch.dict(
            os.environ,
            {
                "VERCEL": "1",
                "VERCEL_ENV": "production",
                "SECRET_KEY": "vercel-test-key",
            },
            clear=True,
        ):
            with self.assertRaisesRegex(RuntimeError, "Set DATABASE_URL"):
                create_app({"DATABASE": self.database})

    def test_postgresql_connection_and_placeholders(self):
        class FakeConnection:
            def __init__(self):
                self.statements = []

            def execute(self, statement, parameters=()):
                self.statements.append((statement, parameters))
                return self

            def commit(self):
                pass

            def close(self):
                pass

        connection = FakeConnection()
        with patch("app.psycopg.connect", return_value=connection) as connect:
            postgres_app = create_app(
                {
                    "TESTING": True,
                    "SECRET_KEY": "test-key",
                    "DATABASE": self.database,
                    "DATABASE_URL": "postgres://example.invalid/tasks",
                }
            )
            self.assertEqual(
                connect.call_args.args[0], "postgresql://example.invalid/tasks"
            )
            self.assertIn("BIGSERIAL", connection.statements[0][0])

            with postgres_app.app_context():
                execute_query("SELECT * FROM tasks WHERE id = ?", (12,))

        self.assertEqual(
            connection.statements[-1],
            ("SELECT * FROM tasks WHERE id = %s", (12,)),
        )

    def test_csrf_protects_task_mutations(self):
        csrf_app = create_app(
            {
                "TESTING": True,
                "SECRET_KEY": "test-key",
                "DATABASE": self.database,
                "WTF_CSRF_ENABLED": True,
            }
        )
        client = csrf_app.test_client()
        response = client.post(
            "/tasks", data={"title": "Blocked without a token"}
        )
        self.assertEqual(response.status_code, 400)
        page = client.get("/")
        token = re.search(
            rb'name="csrf_token" value="([^"]+)"', page.data
        ).group(1).decode()
        response = client.post(
            "/tasks",
            data={"title": "Allowed with a token", "csrf_token": token},
        )
        self.assertEqual(response.status_code, 302)

    def test_theme_menu_and_theme_script_are_available(self):
        response = self.client.get("/")
        self.assertIn(b'id="theme-select"', response.data)
        self.assertIn(b'value="system"', response.data)
        self.assertIn(b'value="light"', response.data)
        self.assertIn(b'value="dim"', response.data)
        self.assertIn(b'name="csrf_token"', response.data)

        script = self.client.get("/static/theme.js")
        self.assertEqual(script.status_code, 200)
        self.assertIn(b"prefers-color-scheme: dark", script.data)
        script.close()


if __name__ == "__main__":
    unittest.main()
