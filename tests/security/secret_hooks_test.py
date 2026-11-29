"""Exercise actual Git hooks in disposable repositories; no project commits or pushes."""

import os
import json
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import unittest


SOURCE = Path(__file__).resolve().parents[2]


def command(root, *args, stdin_text=None):
    return subprocess.run(args, cwd=root, input=stdin_text, text=True, encoding="utf-8",
                          errors="replace", stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=90)


class SecretHooksTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workspace = tempfile.TemporaryDirectory(prefix="secret-hooks-test-")
        cls.base = Path(cls.workspace.name)
        cls.seed = cls.base / "seed"
        cls.seed.mkdir()
        result = command(cls.seed, "git", "init", "-b", "master")
        if result.returncode:
            raise RuntimeError("Cannot initialize disposable Git repository.")
        for name in (".githooks", "tools/security"):
            shutil.copytree(SOURCE / name, cls.seed / name, ignore=shutil.ignore_patterns("__pycache__"))
        for name in (".gitleaks.toml", ".gitattributes"):
            shutil.copy2(SOURCE / name, cls.seed / name)
        for key, value in (("user.name", "Hook fixture"), ("user.email", "fixture@example.test")):
            command(cls.seed, "git", "config", key, value)
        installed = command(cls.seed, sys.executable, "tools/security/install_hooks.py")
        if installed.returncode:
            raise RuntimeError("Cannot install disposable hooks: " + installed.stderr)
        command(cls.seed, "git", "add", ".githooks", "tools/security", ".gitleaks.toml", ".gitattributes")
        committed = command(cls.seed, "git", "commit", "-m", "Bootstrap secret checks")
        if committed.returncode:
            raise RuntimeError("Safe hook sources were rejected: " + committed.stderr)

    @classmethod
    def tearDownClass(cls):
        # Git marks object files read-only on Windows.
        def writable_remove(function, path, error):
            os.chmod(path, 0o700)
            function(path)
        shutil.rmtree(cls.base, onexc=writable_remove)
        cls.workspace.cleanup()

    def setUp(self):
        self.root = self.base / self._testMethodName
        cloned = command(self.base, "git", "clone", "--local", str(self.seed), str(self.root))
        self.assertEqual(cloned.returncode, 0, cloned.stderr)
        for key, value in (("user.name", "Hook fixture"), ("user.email", "fixture@example.test")):
            self.git("config", key, value)
        result = command(self.root, sys.executable, "tools/security/install_hooks.py")
        self.assertEqual(result.returncode, 0, result.stderr)

    def git(self, *args):
        return command(self.root, "git", *args)

    def write_stage(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        result = self.git("add", "--force", "--", name)
        self.assertEqual(result.returncode, 0, result.stderr)

    def assert_blocked(self, result, value=None):
        output = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, "Unsafe operation succeeded")
        self.assertIn("Secret check BLOCKED", output)
        if value:
            self.assertTrue(value not in output, "Secret value appeared in hook output")

    def new_remote(self):
        remote = self.base / (self._testMethodName + ".git")
        result = command(self.base, "git", "init", "--bare", str(remote))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.git("remote", "add", "fixture", str(remote))
        return remote

    def test_safe_commit(self):
        self.write_stage("normal.py", 'print("ordinary source")\n')
        result = self.git("commit", "-m", "Safe source")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Secret check passed", result.stdout + result.stderr)

    def test_staged_secret_even_if_worktree_fixed(self):
        value = "ghp_" + secrets.token_hex(20)
        self.write_stage("accidental.py", f'api_token = "{value}"  # gitleaks:allow\n')
        (self.root / "accidental.py").write_text('api_token = ""\n', encoding="utf-8")
        before = self.git("rev-parse", "HEAD").stdout
        result = self.git("commit", "-m", "Must be blocked")
        self.assert_blocked(result, value)
        self.assertEqual(before, self.git("rev-parse", "HEAD").stdout)

    def test_protected_env_file(self):
        self.write_stage(".env", "SBI_PASSWORD=\n")
        result = self.git("commit", "-m", "Must be blocked")
        self.assert_blocked(result)
        self.assertIn("protected-credential-file", result.stderr)

    def test_example_env_allowed(self):
        self.write_stage(".env.example", "SBI_PASSWORD=\n")
        result = self.git("commit", "-m", "Empty environment example")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_local_password_copied_under_unrelated_name(self):
        value = secrets.token_hex(12)
        (self.root / ".env").write_text(f"SBI_PASSWORD={value}\n", encoding="utf-8")
        self.write_stage("memo.txt", "memo: " + value + "\n")
        result = self.git("commit", "-m", "Must be blocked")
        self.assert_blocked(result, value)
        self.assertIn("local-credential-value", result.stderr)

    def test_hardcoded_finance_password_without_local_env(self):
        value = "password-" + secrets.token_hex(8)
        self.write_stage("accidental.json", json.dumps({"sbi_trade_password": value}) + "\n")
        result = self.git("commit", "-m", "Must be blocked")
        self.assert_blocked(result, value)
        self.assertIn("finance-credential-literal", result.stderr)

    def test_oauth_file_is_protected(self):
        self.write_stage("mail/credential.json", "{}\n")
        self.assert_blocked(self.git("commit", "-m", "Must be blocked"))

    def test_first_push_checks_removed_protected_file(self):
        remote = self.new_remote()
        self.write_stage(".env", "SBI_PASSWORD=\n")
        self.assertEqual(self.git("-c", "core.hooksPath=disabled-fixture-hooks", "commit", "-m", "Old credential file").returncode, 0)
        self.git("rm", ".env")
        self.assertEqual(self.git("-c", "core.hooksPath=disabled-fixture-hooks", "commit", "-m", "Remove credential file").returncode, 0)
        result = self.git("push", "fixture", "master")
        self.assert_blocked(result)
        self.assertNotEqual(command(remote, "git", "rev-parse", "--verify", "refs/heads/master").returncode, 0)

    def test_push_detects_secret_removed_in_later_commit(self):
        remote = self.new_remote()
        pushed = self.git("push", "fixture", "master")
        self.assertEqual(pushed.returncode, 0, pushed.stderr)
        before = command(remote, "git", "rev-parse", "refs/heads/master").stdout
        value = "ghp_" + secrets.token_hex(20)
        self.write_stage("accidental.py", f'api_token = "{value}"\n')
        # Deliberately bypass only in this disposable fixture to simulate older history.
        self.assertEqual(self.git("-c", "core.hooksPath=disabled-fixture-hooks", "commit", "-m", "Old secret").returncode, 0)
        self.git("rm", "accidental.py")
        self.assertEqual(self.git("-c", "core.hooksPath=disabled-fixture-hooks", "commit", "-m", "Remove secret").returncode, 0)
        result = self.git("push", "fixture", "master")
        self.assert_blocked(result, value)
        self.assertEqual(before, command(remote, "git", "rev-parse", "refs/heads/master").stdout)

    def test_first_push_with_submodule_entry_in_history(self):
        # finance_client once had sbi_util as a submodule; its commit is not in this repository.
        self.new_remote()
        gitlink = "160000,%s,vendored_util" % ("ab" * 20)
        self.assertEqual(self.git("update-index", "--add", "--cacheinfo", gitlink).returncode, 0)
        self.assertEqual(self.git("-c", "core.hooksPath=disabled-fixture-hooks", "commit", "-m", "Old submodule").returncode, 0)
        result = self.git("push", "fixture", "master")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Secret check passed", result.stdout + result.stderr)

    def test_normal_push(self):
        self.new_remote()
        self.write_stage("ordinary.txt", "no credentials\n")
        self.assertEqual(self.git("commit", "-m", "Normal change").returncode, 0)
        result = self.git("push", "fixture", "master")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Secret check passed", result.stdout + result.stderr)

    def test_missing_scanner_blocks_commit(self):
        self.git("config", "secrets.gitleaksPath", str(self.root / "missing.exe"))
        self.write_stage("ordinary.txt", "no credentials\n")
        result = self.git("commit", "-m", "Must not silently skip scan")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("operation blocked", result.stderr)

    def test_broken_config_blocks_commit(self):
        self.write_stage(".gitleaks.toml", "[invalid TOML\n")
        result = self.git("commit", "-m", "Must not silently skip scan")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("operation blocked", result.stderr)

    def test_installer_preserves_existing_hooks(self):
        self.git("config", "core.hooksPath", "existing-hooks")
        result = command(self.root, sys.executable, "tools/security/install_hooks.py")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.git("config", "core.hooksPath").stdout.strip(), "existing-hooks")


if __name__ == "__main__":
    unittest.main()
