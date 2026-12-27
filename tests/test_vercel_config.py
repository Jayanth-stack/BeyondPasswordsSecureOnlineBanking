"""Tests ensuring Vercel deployment config, dependencies, and paths are valid."""
import importlib
import json
import os
import pathlib
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import tests  # noqa: F401 - installs mysql mocks and test env defaults

ROOT = pathlib.Path(__file__).resolve().parent.parent


class VercelConfigTests(unittest.TestCase):
    def test_vercel_json_rewrites_to_api_index(self):
        cfg = json.loads((ROOT / "vercel.json").read_text(encoding="utf-8"))
        rewrites = cfg.get("rewrites", [])
        self.assertTrue(
            any(r.get("destination") == "/api/index" for r in rewrites),
            f"Expected rewrite to /api/index, got {rewrites}",
        )

    def test_api_index_exports_flask_app(self):
        with patch("mysql.connector.connect", return_value=MagicMock()), patch(
            "twilio.rest.Client"
        ):
            import api.index as entry

            importlib.reload(entry)
        self.assertTrue(hasattr(entry, "app"))
        self.assertEqual(entry.app.name, "app")

    def test_requirements_txt_has_runtime_deps_and_drops_broken_ones(self):
        lines = [
            line.strip().lower()
            for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        reqs = "\n".join(lines)
        for needed in ("flask-bcrypt", "flask-cors", "python-dotenv", "mysql-connector-python"):
            self.assertIn(needed, reqs)
        for bad in ("mysql~=", "utility~=", "argparse~="):
            self.assertFalse(
                any(line.startswith(bad) for line in lines),
                f"Unexpected broken requirement prefix {bad} in {lines}",
            )

    def test_frontend_js_uses_relative_home_url(self):
        js_dir = ROOT / "static" / "main_js"
        for js_file in sorted(js_dir.glob("*.js")):
            content = js_file.read_text(encoding="utf-8")
            self.assertNotIn("127.0.0.1:5000", content, js_file.name)
            self.assertIn("const homeURL = '/';", content, js_file.name)

    def test_app_defaults_log_file_to_tmp_on_vercel(self):
        with patch.dict(os.environ, {"VERCEL": "1"}, clear=False):
            os.environ.pop("BANK_LOG_FILE", None)
            with patch("mysql.connector.connect", return_value=MagicMock()), patch(
                "twilio.rest.Client"
            ):
                import app as app_module

                importlib.reload(app_module)
        self.assertEqual(app_module._log_file, "/tmp/bank.log")

    def test_get_system_logs_uses_flask3_path_arg(self):
        tmp_log = os.path.join(tempfile.mkdtemp(), "bank.log")
        pathlib.Path(tmp_log).write_text("hello log\n", encoding="utf-8")
        with patch.dict(os.environ, {"BANK_LOG_FILE": tmp_log}, clear=False):
            with patch("mysql.connector.connect", return_value=MagicMock()), patch(
                "twilio.rest.Client"
            ):
                import app as app_module

                importlib.reload(app_module)
                app_module.app.config["TESTING"] = True
                client = app_module.app.test_client()
                with client.session_transaction() as sess:
                    sess["userid"] = "admin1"
                    sess["usertype"] = "admin"
                resp = client.post("/getSystemLogs", json={"userid": "admin1"})
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"hello log", resp.data)
        resp.close()

    def test_link_and_wire_stores_default_to_tmp_on_vercel(self):
        from utility import link, wire

        with patch.dict(
            os.environ,
            {"VERCEL": "1", "LINK_STORE": "sqlite", "WIRE_STORE": "sqlite"},
            clear=False,
        ):
            os.environ.pop("LINK_DB", None)
            os.environ.pop("WIRE_DB", None)
            link_store = link.default_store()
            wire_store = wire.default_store()
        self.assertEqual(link_store.path, "/tmp/link.sqlite")
        self.assertEqual(wire_store.path, "/tmp/wire.sqlite")

    def test_health_endpoint_returns_booleans_only(self):
        with patch("mysql.connector.connect", return_value=MagicMock()), patch(
            "twilio.rest.Client"
        ):
            import app as app_module

            importlib.reload(app_module)
            app_module.app.config["TESTING"] = True
            resp = app_module.app.test_client().get("/health")
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertEqual(data["status"], "ok")
        self.assertIn("secrets_configured", data)
        self.assertIsInstance(data["secrets_configured"]["SECRET_KEY"], bool)

    def test_real_vercel_cold_start_without_db_serves_login(self):
        import subprocess
        import sys

        env = {k: v for k, v in os.environ.items() if not k.startswith("DB_")}
        env["VERCEL"] = "1"
        out = subprocess.check_output(
            [
                sys.executable,
                "-c",
                "import api.index as e; c=e.app.test_client(); print(c.get('/').status_code, c.get('/health').status_code)",
            ],
            cwd=str(ROOT),
            env=env,
            text=True,
        ).strip()
        self.assertEqual(out, "200 200")


if __name__ == "__main__":
    unittest.main()
