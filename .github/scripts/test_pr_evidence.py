"""Tests of the Python check in .github/workflows/pr-evidence.yml.

The reusable workflow runs in the calling repository, so its script stays inline
in the workflow. This test cuts the script out of the YAML, runs it on fixture
pull requests and answers its compare requests from a local server that stands
in for the GitHub API (GITHUB_API_URL).

    python3 .github/scripts/test_pr_evidence.py
"""

import json
import os
import subprocess
import sys
import tempfile
import textwrap
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parents[1] / "workflows" / "pr-evidence.yml"
GUIDE = "https://github.com/happy-dwarf-team/.github/blob/main/CONTRIBUTING.md#evidence"
REPO = "happy-dwarf-team/example"
HEAD = "f" * 40
OLD = "1234567890abcdef1234567890abcdef12345678"
FILLED = "The view before and after, on the same save and build."


def extract_script():
    lines = WORKFLOW.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == "python3 - pr.json <<'PY'")
    end = next(i for i in range(start + 1, len(lines)) if lines[i].strip() == "PY")
    return textwrap.dedent("\n".join(lines[start + 1:end])) + "\n"


def changed(*names, renamed_from=None):
    files = [{"filename": n, "status": "modified"} for n in names]
    if renamed_from:
        files[-1].update(status="renamed", previous_filename=renamed_from)
    return files


class FakeApi(BaseHTTPRequestHandler):
    """Answers GET /repos/<repo>/compare/<base>...<head> from `routes`."""

    routes = {}
    seen = []

    def do_GET(self):
        FakeApi.seen.append(self.path)
        code, payload = FakeApi.routes.get(self.path, (404, {"message": "Not Found"}))
        data = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


def compare_path(base):
    return f"/repos/{REPO}/compare/{base}...{HEAD}"


class PrEvidence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.script = Path(cls.tmp.name) / "check.py"
        cls.script.write_text(extract_script(), encoding="utf-8")
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeApi)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()

    def setUp(self):
        FakeApi.routes = {}
        FakeApi.seen = []

    def route(self, base, status="ahead", files=(), ahead_by=1, code=200):
        FakeApi.routes[compare_path(base)] = (code, {"status": status, "ahead_by": ahead_by, "files": list(files)})

    def run_check(self, body, author="someone", branch="feat/x"):
        pr = {
            "user": {"login": author},
            "head": {"ref": branch, "sha": HEAD},
            "base": {"repo": {"full_name": REPO}},
            "body": body,
        }
        path = Path(self.tmp.name) / "pr.json"
        path.write_text(json.dumps(pr), encoding="utf-8")
        env = dict(os.environ, GH_TOKEN="test-token", GITHUB_API_URL=f"http://127.0.0.1:{self.server.server_port}")
        done = subprocess.run([sys.executable, str(self.script), str(path)], capture_output=True, text=True,
                              encoding="utf-8", env=env, timeout=60)
        self.assertEqual(done.stderr, "")
        return done.returncode, done.stdout

    # Without a Verified build line the check is the old one: the same output, the same exit code, no request.

    def test_no_section(self):
        self.assertEqual(self.run_check("## What and why\n\nStuff."), (1, (
            f"::error::The description has no '## Evidence' section. Show what the pull request changes: {GUIDE}\n")))

    def test_empty_section(self):
        body = "## Evidence\n\n<!-- Verified build: 1234567 -->\n\n## Tested\n\nAll of it, with Verified build: 1234567."
        self.assertEqual(self.run_check(body), (1, (
            "::error::The '## Evidence' section is empty (0 characters outside comments). "
            f"Show what the pull request changes: {GUIDE}\n")))

    def test_exempt(self):
        self.assertEqual(self.run_check("", author="dependabot[bot]", branch="dependabot/x"),
                         (0, "Exempt: dependabot[bot] on dependabot/x.\n"))
        self.assertEqual(self.run_check("", branch="release-please--branches--main"),
                         (0, "Exempt: someone on release-please--branches--main.\n"))

    def test_evidence_without_line(self):
        body = f"## Evidence\n\n{FILLED}\nThe verified build log shows it.\n\n## Tested\n\nVerified build: {OLD}\n"
        self.assertEqual(self.run_check(body), (0, "Evidence: 71 characters.\n"))
        self.assertEqual(FakeApi.seen, [])

    def test_line_in_comment_is_ignored(self):
        body = f"## Evidence\n\n{FILLED}\n<!-- Verified build: {OLD} -->\n"
        self.assertEqual(self.run_check(body), (0, "Evidence: 44 characters.\n"))
        self.assertEqual(FakeApi.seen, [])

    # With a Verified build line.

    def test_head_itself(self):
        self.route(HEAD, status="identical", ahead_by=0)
        code, out = self.run_check(f"## Evidence\n\n{FILLED}\n\nVerified build: {HEAD}\n")
        self.assertEqual(code, 0, out)
        self.assertIn(f"Verified build {HEAD[:12]} is the head.", out)

    def test_only_docs_since(self):
        self.route(OLD[:7], files=changed("README.md", "docs/x/notes.txt", "CHANGELOG.md", "shot.png", "LICENSE"),
                   ahead_by=3)
        code, out = self.run_check(f"## Evidence\n\n{FILLED}\n\n- **Verified build:** `{OLD[:7]}` (EU4 1.37.5)\n")
        self.assertEqual(code, 0, out)
        self.assertIn("3 commits since, which change no code (5 files of docs)", out)
        self.assertEqual(FakeApi.seen, [compare_path(OLD[:7])])

    def test_code_since_fails_and_names_files(self):
        self.route(OLD, files=changed("README.md", "src/hook.cpp", "CMakeLists.txt"))
        code, out = self.run_check(f"## Evidence\n\n{FILLED}\n\nVerified build: {OLD}\n")
        self.assertEqual(code, 1, out)
        self.assertIn(f"::error::Verified build {OLD[:12]}: 2 files other than docs changed since", out)
        self.assertIn("CMakeLists.txt, src/hook.cpp.", out)
        self.assertNotIn("README.md", out)
        self.assertIn("rerun the game test on the head and update the line", out)
        self.assertIn("(changes since: <why they cannot affect the result>)", out)

    def test_note_turns_failure_into_notice(self):
        self.route(OLD, files=changed("src/hook.cpp"))
        line = f"Verified build: {OLD} (changes since: only the log message text (no logic))"
        code, out = self.run_check(f"## Evidence\n\n{FILLED}\n\n{line}\n")
        self.assertEqual(code, 0, out)
        self.assertIn(f"::notice::Verified build {OLD[:12]}: 1 files other than docs changed since (src/hook.cpp).", out)
        self.assertIn("cannot affect the result: only the log message text (no logic)", out)
        self.assertNotIn("::error::", out)

    def test_empty_note_still_fails(self):
        self.route(OLD, files=changed("src/hook.cpp"))
        code, out = self.run_check(f"## Evidence\n\n{FILLED}\n\nVerified build: {OLD} (changes since: )\n")
        self.assertEqual(code, 1, out)

    def test_renamed_from_code(self):
        self.route(OLD, files=changed("docs/old-script.md", renamed_from="scripts/run.ps1"))
        code, out = self.run_check(f"## Evidence\n\n{FILLED}\n\nVerified build: {OLD}\n")
        self.assertEqual(code, 1, out)
        self.assertIn("scripts/run.ps1", out)

    def test_too_many_files_counts_as_code(self):
        self.route(OLD, files=changed(*[f"docs/{i}.md" for i in range(300)]))
        code, out = self.run_check(f"## Evidence\n\n{FILLED}\n\nVerified build: {OLD}\n")
        self.assertEqual(code, 1, out)
        self.assertIn("the comparison lists only the first 300 files", out)

    def test_not_on_branch(self):
        self.route(OLD, status="diverged")
        code, out = self.run_check(f"## Evidence\n\n{FILLED}\n\nVerified build: {OLD}\n")
        self.assertEqual(code, 1, out)
        self.assertIn(f"::error::Verified build {OLD[:12]} is not on this pull request's branch", out)

    def test_unknown_commit(self):
        code, out = self.run_check(f"## Evidence\n\n{FILLED}\n\nVerified build: deadbee\n")
        self.assertEqual(code, 1, out)
        self.assertIn(f"::error::Verified build deadbee: {REPO} has no such commit.", out)

    def test_api_failure(self):
        self.route(OLD, code=500)
        code, out = self.run_check(f"## Evidence\n\n{FILLED}\n\nVerified build: {OLD}\n")
        self.assertEqual(code, 1, out)
        self.assertIn("failed (HTTP 500", out)

    def test_line_without_commit(self):
        code, out = self.run_check(f"## Evidence\n\n{FILLED}\n\nVerified build: the release build\n")
        self.assertEqual(code, 1, out)
        self.assertIn("::error::'Verified build: the release build' names no commit.", out)
        self.assertEqual(FakeApi.seen, [])

    def test_link_forms(self):
        self.route(OLD, status="identical", ahead_by=0)
        for form in (f"[{OLD[:7]}](https://github.com/{REPO}/commit/{OLD})", f"https://github.com/{REPO}/commit/{OLD}"):
            sha = OLD[:7] if form.startswith("[") else OLD
            self.route(sha, status="identical", ahead_by=0)
            code, out = self.run_check(f"## Evidence\n\n{FILLED}\n\nVerified build: {form}\n")
            self.assertEqual(code, 0, out)

    def test_every_line_is_checked(self):
        self.route(HEAD, status="identical", ahead_by=0)
        self.route(OLD, files=changed("src/hook.cpp"))
        body = f"## Evidence\n\n{FILLED}\n\n### Verify\n\nVerified build: {HEAD}\n\n### Long play\n\nVerified build: {OLD}\n"
        code, out = self.run_check(body)
        self.assertEqual(code, 1, out)
        self.assertIn("is the head.", out)
        self.assertEqual(len(FakeApi.seen), 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
