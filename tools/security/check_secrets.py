"""Local Git secret checks. Never print matching content or credential values."""

import argparse
import base64
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.parse import quote


VERSION = "8.30.1"
SECRET_NAME = re.compile(r"password|passwd|secret|token|api[_-]?key|sbi_id|mt5_id|cc_access_id", re.I)
OBJECT_ID = re.compile(r"[0-9a-fA-F]{40}(?:[0-9a-fA-F]{24})?\Z")
REPORT = ('{{range .}}{{printf "{\\\"file\\\":%q,\\\"line\\\":%d,'
          '\\\"rule\\\":%q,\\\"commit\\\":%q}\\n" .File .StartLine .RuleID .Commit}}{{end}}')


class CheckError(RuntimeError):
    pass


def run_git(root, *args):
    result = subprocess.run(["git", "-C", str(root), *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode:
        raise CheckError("Cannot inspect Git objects; check repository state and fetch missing remote history.")
    return result.stdout


def protected_path(name):
    path = name.replace("\\", "/").lower()
    base = path.rsplit("/", 1)[-1]
    if base == ".env" or base.startswith(".env.") and base != ".env.example":
        return True
    if base in {"credential.json", "credentials.json", "token.json", "id_rsa", "id_ed25519",
                "cookies", "login data", "web data", "local state", "devtoolsactiveport"}:
        return True
    return base.endswith((".p12", ".pfx")) or "/sbi_util/profile/" in "/" + path


def local_secrets(root):
    """Add exact matches for local finance credentials to Gitleaks' general rules."""
    values = set()
    settings = {}
    for path in sorted(root.glob(".env*")):
        if not path.is_file() or path.name == ".env.example":
            continue
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            match = re.match(r"(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)", line.strip())
            if not match:
                continue
            key, value = match.groups()
            value = value.strip()
            if value[:1] in ("'", '"') and value[-1:] == value[:1]:
                value = value[1:-1]
            else:
                value = value.split(" #", 1)[0].rstrip()
            settings[key] = value
            if SECRET_NAME.search(key) and len(value) >= 4:
                values.add(value)
    mail = root / "src/finance_client/sbi/sbi_util/sbi_util/mail"
    sources = {mail / name for name in ("credential.json", "credentials.json", "token.json")}
    for key in ("SBI_GMAIL_CREDENTIALS_FILE", "SBI_GMAIL_TOKEN_FILE"):
        if settings.get(key):
            sources.add((root / Path(settings[key]).expanduser()).resolve())

    def collect(data):
        if isinstance(data, dict):
            for key, value in data.items():
                if SECRET_NAME.search(key) and isinstance(value, str) and len(value) >= 4:
                    values.add(value)
                collect(value)
        elif isinstance(data, list):
            for value in data:
                collect(value)

    for path in sources:
        if path.is_file():
            collect(json.loads(path.read_text(encoding="utf-8-sig")))
    encoded = set()
    for value in values:
        encoded.update((value.encode(), quote(value, safe="").encode(),
                        json.dumps(value, ensure_ascii=True)[1:-1].encode()))
        if len(value) >= 8:
            encoded.update((base64.b64encode(value.encode()), base64.urlsafe_b64encode(value.encode()).rstrip(b"=")))
    return encoded


def inspect_objects(root, objects):
    findings = []
    secrets = local_secrets(root)
    inspected = set()
    for revision, name in objects:
        if protected_path(name):
            findings.append({"file": name, "rule": "protected-credential-file", "commit": revision})
            continue
        identity = run_git(root, "rev-parse", revision + ":" + name).strip()
        if identity in inspected:
            continue
        # A submodule entry (gitlink) points at a commit in another repository, which
        # is not in this object store; its own repository runs its own checks.
        entry = (run_git(root, "ls-tree", "-z", revision, "--", name) if revision
                 else run_git(root, "ls-files", "-s", "-z", "--", name))
        if entry.startswith(b"160000 "):
            inspected.add(identity)
            continue
        inspected.add(identity)
        data = run_git(root, "cat-file", "blob", identity.decode("ascii"))
        if any(value in data for value in secrets):
            findings.append({"file": name, "rule": "local-credential-value", "commit": revision})
    return findings


def scan_gitleaks(root, options):
    configured = run_git(root, "config", "--get", "secrets.gitleaksPath").decode().strip()
    executable = Path(configured)
    if not executable.is_file():
        raise CheckError("Gitleaks is missing. Run: python tools/security/install_hooks.py")
    version = subprocess.run([str(executable), "version"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if version.returncode or version.stdout.decode().strip().removeprefix("v") != VERSION:
        raise CheckError("Unexpected Gitleaks version. Run: python tools/security/install_hooks.py")
    with tempfile.TemporaryDirectory(prefix="finance-secret-check-") as directory:
        template = Path(directory) / "metadata.tmpl"
        template.write_text(REPORT, encoding="utf-8")
        ignore = Path(directory) / ".gitleaksignore"
        ignore.write_text("", encoding="utf-8")
        result = subprocess.run([
            str(executable), "git", "--no-banner", "--no-color", "--redact=100", "--log-level=error",
            "--exit-code=42", "--ignore-gitleaks-allow", "--max-archive-depth=2", "--timeout=120",
            "--config", str(root / ".gitleaks.toml"), "--gitleaks-ignore-path", str(ignore),
            "--report-format=template", "--report-template", str(template),
            "--report-path=-", *options, str(root),
        ], stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=root, timeout=150)
    if result.returncode not in (0, 42):
        # Native error messages may contain source text. Do not forward them.
        raise CheckError("Gitleaks could not complete the scan. Check its installation and .gitleaks.toml.")
    findings = [json.loads(line) for line in result.stdout.decode("utf-8").splitlines() if line.strip()]
    if result.returncode == 42 and not findings:
        raise CheckError("Gitleaks reported a finding but no safe metadata was returned.")
    return findings


def split_names(data):
    return [name.decode("utf-8") for name in data.split(b"\0") if name]


def staged(root):
    names = split_names(run_git(root, "diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z"))
    if not names:
        return [], 0
    findings = inspect_objects(root, [("", name) for name in names])
    findings.extend(scan_gitleaks(root, ["--pre-commit", "--staged"]))
    return findings, len(names)


def history(root, new, old=None):
    for value in (new, old):
        if value is not None and not OBJECT_ID.fullmatch(value):
            raise CheckError("Invalid Git object ID in push information.")
    new = run_git(root, "rev-parse", new + "^{commit}").decode().strip()
    revisions = [new]
    if old:
        old = run_git(root, "rev-parse", old + "^{commit}").decode().strip()
        revisions.append("^" + old)
    commits = run_git(root, "rev-list", *revisions).decode().splitlines()
    if not commits:
        return [], 0
    objects = []
    for commit in commits:
        names = split_names(run_git(root, "diff-tree", "--root", "-m", "--no-commit-id",
                                    "--diff-filter=ACMR", "--name-only", "-r", "-z", commit))
        objects.extend((commit, name) for name in dict.fromkeys(names))
    findings = inspect_objects(root, objects)
    # -m includes changes introduced by merge commits as well as normal commits.
    findings.extend(scan_gitleaks(root, ["--log-opts=" + " ".join(["--full-history", "-m", *revisions])]))
    return findings, len(commits)


def pre_push(root, lines):
    findings, count = [], 0
    for line in lines:
        fields = line.split()
        if len(fields) != 4:
            raise CheckError("Invalid pre-push input; scan was not completed.")
        _, new, _, old = fields
        if not OBJECT_ID.fullmatch(new) or not OBJECT_ID.fullmatch(old):
            raise CheckError("Invalid Git object ID in push information.")
        if set(new) == {"0"}:
            continue  # Deleting a remote ref sends no new content.
        found, scanned = history(root, new, None if set(old) == {"0"} else old)
        findings.extend(found)
        count += scanned
    return findings, count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("staged", "pre-push", "history"))
    parser.add_argument("--new")
    parser.add_argument("--old")
    args = parser.parse_args()
    try:
        root = Path(run_git(Path.cwd(), "rev-parse", "--show-toplevel").decode().strip())
        if args.mode == "staged":
            findings, count = staged(root)
        elif args.mode == "pre-push":
            findings, count = pre_push(root, sys.stdin.read().splitlines())
        else:
            if not args.new:
                raise CheckError("history mode requires --new with a commit ID.")
            findings, count = history(root, args.new, args.old)
        if findings:
            print("Secret check BLOCKED: remove the sensitive data before committing or pushing.", file=sys.stderr)
            for finding in findings[:20]:
                print(json.dumps({key: finding[key] for key in ("file", "line", "rule", "commit") if key in finding}), file=sys.stderr)
            print("Secret values and matching source lines are not displayed.", file=sys.stderr)
            return 1
        print(f"Secret check passed ({args.mode}: {count} files/commits checked).")
        return 0
    except CheckError as error:
        print("Secret check could not finish; operation blocked. " + str(error), file=sys.stderr)
        return 2
    except (OSError, ValueError, subprocess.TimeoutExpired):
        print("Secret check could not finish; operation blocked. Run python tools/security/install_hooks.py and check repository state/configuration.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
