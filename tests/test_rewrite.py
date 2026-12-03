import json
from datetime import datetime
from pathlib import Path
import shutil
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request

import app


@unittest.skipUnless(shutil.which("git"), "Git is required")
class RewriteTests(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        self.root = Path(self.home.name)
        self.remote = self.root / "art.git"
        self.repo_id = 100
        self.api_actions = []
        self.new_default = "main"
        self.user = {"login": "test-owner", "id": 321}
        self.repo = {"full_name": "test-owner/GitHub-Art-Activity", "owner": {"id": 321},
                     "default_branch": "main", "private": True, "fork": False,
                     "id": self.repo_id, "permissions": {"push": True, "admin": True}}
        self.api = patch.object(app, "github_request", side_effect=self.fake_api)
        self.mock_api = self.api.start()
        self.addCleanup(self.api.stop)
        for key, value in (("github_user", lambda: self.user), ("git_identity", lambda: ("Art Test", "art@test.invalid")),
                           ("repo_url", lambda _: str(self.remote))):
            patcher = patch.object(app, key, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.payload = {"commitsPerDay": 3, "dates": [datetime.now().astimezone().date().isoformat()],
                        "confirmRepo": "test-owner/GitHub-Art-Activity", "confirmReset": True}

    def fake_api(self, method, path, payload=None):
        expected = "/repos/test-owner/GitHub-Art-Activity"
        self.api_actions.append(method)
        if method == "POST":
            self.assertEqual(path, "/user/repos")
            self.assertFalse(self.remote.exists())
            self.assertEqual(payload["name"], "GitHub-Art-Activity")
            self.assertTrue(payload["private"])
            self.assertFalse(payload["auto_init"])
            self.repo_id += 1
            self.repo.update(id=self.repo_id, default_branch=self.new_default)
            app.run_git(["init", "--bare", "-b", self.new_default, str(self.remote)], self.root)
            return 201, dict(self.repo)
        self.assertEqual(path, expected)
        if method == "GET":
            return (200, dict(self.repo)) if self.remote.exists() else (404, {})
        self.assertEqual(method, "DELETE")
        self.assertTrue(self.remote.exists())
        self.remote.rename(self.root / f"archived-{self.repo_id}.git")
        return 204, {}

    def git(self, *args):
        return app.run_git(list(args), self.remote).stdout.strip()

    def test_create_and_replace_leave_no_old_parent(self):
        self.assertEqual(app.publish(self.payload)["total"], 3)
        old = self.git("rev-parse", "main")
        self.assertEqual(self.git("rev-list", "--count", "main"), "3")
        self.assertEqual(app.publish(self.payload | {"commitsPerDay": 1})["total"], 1)
        self.assertNotEqual(self.git("rev-parse", "main"), old)
        self.assertEqual(self.git("rev-list", "--count", "main"), "1")
        self.assertEqual(self.git("show", "main:commit-counter.txt"), "1")
        self.assertEqual(self.api_actions, ["GET", "POST", "GET", "GET", "DELETE", "POST"])
        self.assertEqual(self.repo_id, 102)
        old_store = self.root / "archived-101.git"
        self.assertEqual(app.run_git(["rev-parse", "main"], old_store).stdout.strip(), old)

    def test_account_default_branch_is_supported(self):
        self.new_default = "trunk"
        app.publish(self.payload)
        self.assertEqual(self.git("rev-list", "--count", "trunk"), "3")
        app.publish(self.payload | {"commitsPerDay": 1})
        self.assertEqual(self.git("rev-list", "--count", "trunk"), "1")

    def test_missing_explicit_confirmation_does_not_call_github(self):
        with self.assertRaises(app.AppError):
            app.publish(self.payload | {"confirmReset": False})
        self.assertEqual(self.api_actions, [])

    def test_generate_before_deleting_and_failure_keeps_original(self):
        app.publish(self.payload)
        old = self.git("rev-parse", "main")
        with patch.object(app, "fast_import_art", side_effect=app.AppError("synthetic")), self.assertRaises(app.AppError):
            app.publish(self.payload)
        self.assertEqual(self.git("rev-parse", "main"), old)
        self.assertNotIn("DELETE", self.api_actions)

    def test_failed_delete_does_not_create(self):
        app.publish(self.payload)
        old = self.git("rev-parse", "main")
        def fake(method, path, payload=None):
            if method == "DELETE":
                return 403, {}
            return self.fake_api(method, path, payload)
        with patch.object(app, "github_request", side_effect=fake), self.assertRaises(app.AppError):
            app.publish(self.payload)
        self.assertEqual(self.git("rev-parse", "main"), old)
        self.assertEqual(self.api_actions.count("POST"), 1)

    def test_create_failure_after_delete_reports_partial_result(self):
        app.publish(self.payload)
        def fake(method, path, payload=None):
            if method == "POST":
                raise app.AppError("synthetic")
            return self.fake_api(method, path, payload)
        with patch.object(app, "github_request", side_effect=fake), self.assertRaisesRegex(app.AppError, "удалён, но новый не создан"):
            app.publish(self.payload)
        self.assertFalse(self.remote.exists())
        self.assertTrue((self.root / "archived-101.git").exists())

    def test_unknown_branch_not_touched(self):
        app.publish(self.payload)
        old = self.git("rev-parse", "main")
        self.git("branch", "keep", "main")
        with self.assertRaises(app.AppError):
            app.publish(self.payload | {"commitsPerDay": 1})
        self.assertEqual(self.git("rev-parse", "main"), old)
        self.assertEqual(self.git("rev-parse", "keep"), old)

    def test_public_and_source_repo_rejected(self):
        app.publish(self.payload)
        old = self.git("rev-parse", "main")
        for changed in ({"private": False}, {"full_name": "test-owner/GitHub-Art-Activity-App"}, {"owner": {"id": 999}}):
            with self.subTest(changed=changed), patch.dict(self.repo, changed):
                with self.assertRaises(app.AppError):
                    app.publish(self.payload)
                self.assertEqual(self.git("rev-parse", "main"), old)
                self.assertNotIn("DELETE", self.api_actions)

    def test_concurrent_push_is_rejected_before_delete(self):
        app.publish(self.payload)
        old = self.git("rev-parse", "main")
        prepare = app.fast_import_art
        def race(*args):
            prepare(*args)
            self.git("update-ref", "refs/heads/main", f"{old}^")
        with patch.object(app, "fast_import_art", side_effect=race):
            with self.assertRaises(app.AppError):
                app.publish(self.payload | {"commitsPerDay": 1})
        self.assertEqual(self.git("rev-parse", "main"), self.git("rev-parse", f"{old}^"))
        self.assertNotIn("DELETE", self.api_actions)

    def test_local_http_old_delete_removed_and_cross_origin_blocked(self):
        with app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler) as server:
            background = threading.Thread(target=server.serve_forever, daemon=True)
            background.start()
            self.addCleanup(background.join, 2)
            try:
                base = f"http://127.0.0.1:{server.server_address[1]}"
                with urllib.request.urlopen(base, timeout=5) as response:
                    html = response.read().decode("utf-8")
                    self.assertIn('id="publish"', html)
                    self.assertNotIn('id="deleteRepo"', html)
                def post(path, origin):
                    request = urllib.request.Request(base + path, data=json.dumps(self.payload).encode(),
                        headers={"Origin": origin, "Content-Type": "application/json"}, method="POST")
                    return urllib.request.urlopen(request, timeout=10)
                with self.assertRaises(urllib.error.HTTPError) as err:
                    post("/api/repo/delete", base)
                self.assertEqual(err.exception.code, 404)
                with self.assertRaises(urllib.error.HTTPError) as err:
                    post("/api/publish", base)
                self.assertEqual(err.exception.code, 404)
                with self.assertRaises(urllib.error.HTTPError) as err:
                    post("/api/publish-reset", "https://example.test")
                self.assertEqual(err.exception.code, 403)
                with post("/api/publish-reset", base) as response:
                    self.assertEqual(json.load(response)["total"], 3)
            finally:
                server.shutdown()
