import json
from datetime import datetime
import os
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
        app.run_git(["init", "--bare", "-b", "main", str(self.remote)], self.root)
        self.user = {"login": "test-owner", "id": 321}
        self.repo = {"full_name": "test-owner/GitHub-Art-Activity", "owner": {"id": 321},
                     "default_branch": "main", "private": True, "fork": False, "permissions": {"push": True}}
        self.api = patch.object(app, "github_request", side_effect=self.fake_api)
        self.mock_api = self.api.start()
        self.addCleanup(self.api.stop)
        for key, value in (("github_user", lambda: self.user), ("git_identity", lambda: ("Art Test", "art@test.invalid")),
                           ("repo_url", lambda _: str(self.remote))):
            patcher = patch.object(app, key, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.payload = {"commitsPerDay": 3, "dates": [datetime.now().astimezone().date().isoformat()],
                        "confirmRepo": "test-owner/GitHub-Art-Activity"}

    def fake_api(self, method, path, payload=None):
        self.assertIn(method, {"GET", "POST"})
        self.assertNotIn("-App", path)
        return 200, self.repo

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

    def test_unknown_branch_not_touched(self):
        app.publish(self.payload)
        old = self.git("rev-parse", "main")
        self.git("branch", "keep", "main")
        with self.assertRaises(app.AppError):
            app.publish(self.payload | {"commitsPerDay": 1})
        self.assertEqual(self.git("rev-parse", "main"), old)
        self.assertEqual(self.git("rev-parse", "keep"), old)

    def test_public_and_source_repo_rejected(self):
        for changed in ({"private": False}, {"full_name": "test-owner/GitHub-Art-Activity-App"}, {"owner": {"id": 999}}):
            with self.subTest(changed=changed), patch.dict(self.repo, changed):
                with self.assertRaises(app.AppError):
                    app.publish(self.payload)
                self.assertEqual(self.git("for-each-ref", "refs/heads"), "")

    def test_concurrent_push_is_rejected_by_exact_lease(self):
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
                    post("/api/publish", "https://example.test")
                self.assertEqual(err.exception.code, 403)
                with post("/api/publish", base) as response:
                    self.assertEqual(json.load(response)["total"], 3)
            finally:
                server.shutdown()
