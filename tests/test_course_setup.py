"""Offline checks. No package downloads, account lookups, or service launches."""

import contextlib
import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("course_setup", ROOT / "scripts" / "setup_course.py")
setup = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(setup)


class CourseSetupTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve() / "class project"
        self.source = self.root / "src" / "viewpoint_archive" / "__init__.py"
        self.source.parent.mkdir(parents=True)
        self.source.touch()
        (self.root / "app.py").touch()
        (self.root / "pyproject.toml").touch()
        (self.root / "requirements.lock").write_text("# pin\nexample==1.0\n", encoding="ascii")
        self.env = self.root / ".venv"
        self.python = self.env / "Scripts" / "python.exe"
        self.stdout = io.StringIO()
        self.enterContext(contextlib.redirect_stdout(self.stdout))
        self.process = self.enterContext(patch.object(setup.subprocess, "run"))
        self.enterContext(patch.object(setup, "model_cli_present", return_value=False))
        self.enterContext(patch.object(sys, "version_info", (3, 12, 4)))

    def create_env(self):
        self.python.parent.mkdir(parents=True)
        self.python.touch()
        (self.env / "pyvenv.cfg").touch()

    def local(self):
        self.enterContext(patch.object(sys, "prefix", str(self.env)))
        self.enterContext(patch.object(sys, "executable", str(self.python)))

    def test_absent_env_then_reuse_existing_env(self):
        def invoke(command, **kwargs):
            if "venv" in command:
                self.create_env()

        self.process.side_effect = invoke
        self.assertEqual(setup.main(self.root, local=False), 0)
        self.assertEqual(self.process.call_args_list[0].args[0][-3:], ["-m", "venv", ".venv"])
        self.assertEqual(self.process.call_args_list[1].args[0][0], str(self.python))
        self.process.reset_mock()
        self.assertEqual(setup.main(self.root, local=False), 0)
        self.process.assert_called_once()
        self.assertEqual(self.process.call_args.args[0][-1], "--local")

    def test_missing_file_or_partial_env_does_not_trigger_replacement(self):
        self.env.mkdir()
        self.assertEqual(setup.main(self.root, local=False), 1)
        (self.root / "app.py").unlink()
        self.assertEqual(setup.main(self.root, local=False), 1)
        self.assertIn("Missing app.py", self.stdout.getvalue())
        self.process.assert_not_called()

    def test_wrong_version_or_global_prefix_never_invokes_pip(self):
        self.assertEqual(setup.main(self.root, local=True), 1)
        self.local()
        with patch.object(sys, "version_info", (3, 13, 1)):
            self.assertEqual(setup.main(self.root, local=True), 1)
            self.assertEqual(setup.main(self.root, local=False), 1)
        self.process.assert_not_called()
        self.assertIn("DeepCheck.html", self.stdout.getvalue())

    def test_lock_and_editable_origin_must_match(self):
        with patch.object(setup.importlib.util, "find_spec", return_value=SimpleNamespace(
                origin=str(self.source))) as spec:
            with patch.object(setup.importlib.metadata, "version", return_value="1.0") as version:
                self.assertTrue(setup.ready(self.root))
                version.return_value = "2.0"
                self.assertFalse(setup.ready(self.root))
                version.side_effect = setup.importlib.metadata.PackageNotFoundError("example")
                self.assertFalse(setup.ready(self.root))
                spec.return_value = SimpleNamespace(origin=str(self.root / "another" / "__init__.py"))
                self.assertFalse(setup.ready(self.root))

    def test_ready_env_without_cli_still_opens_workbench_no_login(self):
        self.local()
        with patch.object(setup, "ready", return_value=True):
            self.assertEqual(setup.main(self.root, local=True), 0)
        self.process.assert_called_once()
        command = self.process.call_args.args[0]
        self.assertIn("streamlit", command)
        self.assertIn("127.0.0.1", command)
        self.assertIn("8501", command)
        self.assertIn("No model CLI found", self.stdout.getvalue())
        self.assertIn("DeepCheck.html", self.stdout.getvalue())

    def test_missing_dependencies_install_inside_env_then_start(self):
        self.local()
        with patch.object(setup.importlib.util, "find_spec", return_value=None):
            self.assertEqual(setup.main(self.root, local=True), 0)
        commands = [call.args[0] for call in self.process.call_args_list]
        self.assertTrue(all(cmd[0] == str(self.python) for cmd in commands))
        self.assertIn("ensurepip", commands[0])
        self.assertEqual(commands[1][-3:], ["install", "-r", "requirements.lock"])
        self.assertIn("--require-virtualenv", commands[1])
        self.assertEqual(commands[2][-4:], ["install", "-e", ".", "--no-deps"])
        self.assertIn("streamlit", commands[3])

    def test_install_failure_does_not_launch(self):
        self.local()
        self.process.side_effect = subprocess.CalledProcessError(1, ["pip", "install"])
        with patch.object(setup, "ready", return_value=False):
            self.assertEqual(setup.main(self.root, local=True), 1)
        self.process.assert_called_once()
        self.assertIn("DeepCheck.html", self.stdout.getvalue())

    @unittest.skipUnless(os.name == "nt", "Windows launcher")
    def test_real_batch_rejects_incomplete_env_with_spaces(self):
        self.env.mkdir()
        batch = self.root / "Setup-DeepCheck.cmd"
        batch.write_bytes((ROOT / batch.name).read_bytes())
        with subprocess.Popen(
            ["cmd.exe", "/d", "/c", str(batch)], cwd=self.root, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        ) as process:
            output, _ = process.communicate(input=b"x\r\n", timeout=10)
        self.assertEqual(process.returncode, 1)
        self.assertIn(b"incomplete", output)
        self.assertIn(b"DeepCheck.html", output)


if __name__ == "__main__":
    unittest.main()
