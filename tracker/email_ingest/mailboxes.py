"""Where alert emails are read from. Every mailbox is read-only: nothing is marked read, moved or deleted.

  imap       Any IMAP mailbox, including Gmail. Needs an app password (Google account > Security >
             App passwords, which needs 2-Step Verification). Standard library only.
  gmail_api  The Gmail API with OAuth on your own computer. Needs a Google Cloud OAuth client
             (credentials.json) and `pip install -r requirements-gmail.txt`. The first run opens a
             browser to sign in; the token is saved next to the database.
  files      .eml files in a folder (or single files). For testing, or for emails you saved by hand.
"""
from __future__ import annotations

import base64
import imaplib
import logging
import os
import subprocess
import sys
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path

log = logging.getLogger("tracker")

GMAIL_SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]


class MailboxError(RuntimeError):
    pass


def gmail_query(cfg: dict, days: int) -> str:
    senders = " OR ".join(f"from:{s}" for s in cfg["senders"])
    excluded = " ".join(f"-from:{s}" for s in cfg["exclude_senders"])
    return " ".join(x for x in (f"({senders})", excluded, f"newer_than:{days}d", cfg.get("query", "")) if x)


KEYCHAIN_SERVICE = "cartracker-imap"


def imap_password(cfg: dict) -> str | None:
    """The app password: from the environment variable named in [email], or else (on a Mac) from the login
    Keychain, where `security add-generic-password -s cartracker-imap -a <imap_user> -w` stores it. The Keychain
    works for the daily LaunchAgent run, which doesn't see variables exported in a Terminal."""
    password = os.environ.get(cfg.get("imap_password_env") or "")
    if password:
        return password
    service = cfg.get("keychain_service", KEYCHAIN_SERVICE)
    if sys.platform != "darwin" or not service or not cfg.get("imap_user"):
        return None
    try:
        out = subprocess.run(["security", "find-generic-password", "-s", service, "-a", cfg["imap_user"], "-w"],
                             capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() or None if out.returncode == 0 else None


class ImapMailbox:
    def __init__(self, cfg: dict):
        self.cfg = cfg

    def messages(self, days: int) -> Iterator[bytes]:
        host, user = self.cfg["imap_host"], self.cfg["imap_user"]
        password = imap_password(self.cfg)
        if not user or not password:
            raise MailboxError(
                f"IMAP needs imap_user in [email] and an app password: in the {self.cfg['imap_password_env']} environment "
                f"variable, or on a Mac in the Keychain (security add-generic-password -s {KEYCHAIN_SERVICE} -a {user or '<imap_user>'} -w). "
                "For Gmail, use an app password, not your normal one."
            )
        conn = imaplib.IMAP4_SSL(host, int(self.cfg["imap_port"]))
        try:
            conn.login(user, password)
            status, _ = conn.select(_quote(self.cfg["imap_folder"]), readonly=True)
            if status != "OK":
                raise MailboxError(f"Couldn't open the IMAP folder '{self.cfg['imap_folder']}'.")
            if "gmail" in host:
                status, data = conn.uid("SEARCH", "X-GM-RAW", _quote(gmail_query(self.cfg, days)))
            else:
                since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%d-%b-%Y")
                uids: list[bytes] = []
                for sender in self.cfg["senders"]:
                    status, part = conn.uid("SEARCH", "SINCE", since, "FROM", _quote(sender))
                    uids += part[0].split() if status == "OK" and part and part[0] else []
                data = [b" ".join(sorted(set(uids), key=int))]
            if status != "OK":
                raise MailboxError(f"IMAP search failed: {data}")
            for uid in (data[0] or b"").split():
                status, msg = conn.uid("FETCH", uid, "(BODY.PEEK[])")  # PEEK: don't mark as read
                if status == "OK" and msg and isinstance(msg[0], tuple):
                    yield msg[0][1]
        finally:
            try:
                conn.logout()
            except Exception:  # pragma: no cover
                pass


def _quote(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


class GmailApiMailbox:
    def __init__(self, cfg: dict, token_dir: Path):
        self.cfg = cfg
        self.credentials_path = Path(cfg["gmail_credentials"]).expanduser()
        self.token_path = Path(cfg.get("gmail_token") or token_dir / "gmail-token.json").expanduser()

    def _service(self):
        try:
            from google.auth.transport.requests import Request
            from google.oauth2.credentials import Credentials
            from google_auth_oauthlib.flow import InstalledAppFlow
            from googleapiclient.discovery import build
        except ImportError as e:
            raise MailboxError("The Gmail API backend needs: pip install -r requirements-gmail.txt") from e
        creds = None
        if self.token_path.exists():
            creds = Credentials.from_authorized_user_file(str(self.token_path), GMAIL_SCOPES)
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        if not creds or not creds.valid:
            if not self.credentials_path.exists():
                raise MailboxError(
                    f"No OAuth client file at {self.credentials_path}. Download it from Google Cloud Console "
                    "(APIs & Services > Credentials > OAuth client ID > Desktop app) and set gmail_credentials."
                )
            flow = InstalledAppFlow.from_client_secrets_file(str(self.credentials_path), GMAIL_SCOPES)
            creds = flow.run_local_server(port=0)
            self.token_path.parent.mkdir(parents=True, exist_ok=True)
            self.token_path.write_text(creds.to_json())
            os.chmod(self.token_path, 0o600)
        return build("gmail", "v1", credentials=creds, cache_discovery=False)

    def messages(self, days: int) -> Iterator[bytes]:
        svc = self._service()
        q = gmail_query(self.cfg, days)
        token = None
        while True:
            resp = svc.users().messages().list(userId="me", q=q, pageToken=token, maxResults=100).execute()
            for m in resp.get("messages", []):
                full = svc.users().messages().get(userId="me", id=m["id"], format="raw").execute()
                yield base64.urlsafe_b64decode(full["raw"].encode())
            token = resp.get("nextPageToken")
            if not token:
                break


class FilesMailbox:
    def __init__(self, paths: list[Path]):
        self.paths = paths

    def messages(self, days: int) -> Iterator[bytes]:
        for p in self.paths:
            files = sorted(p.glob("*.eml")) if p.is_dir() else [p]
            for f in files:
                yield f.read_bytes()


PLACEHOLDER_USERS = {"", "you@example.com"}


def not_set_up(cfg: dict, token_dir: Path) -> str | None:
    """Why email reading can't run yet (no account, password or credentials), or None if it looks set up."""
    backend = cfg.get("backend", "imap")
    if backend == "imap":
        if (cfg.get("imap_user") or "").strip().lower() in PLACEHOLDER_USERS:
            return "no imap_user in [email]"
        if not imap_password(cfg):
            return f"no app password (the {cfg.get('imap_password_env')} environment variable or the Mac Keychain)"
        return None
    if backend == "gmail_api":
        creds = Path(cfg.get("gmail_credentials") or "credentials.json").expanduser()
        token = Path(cfg["gmail_token"]).expanduser() if cfg.get("gmail_token") else token_dir / "gmail-token.json"
        if not creds.exists() and not token.exists():
            return f"no Gmail credentials file ({creds}) or saved token"
        return None
    if backend == "files" and not cfg.get("files"):
        return "no files listed in [email] files"
    return None


def open_mailbox(cfg: dict, token_dir: Path, files: list[Path] | None = None):
    if files:
        return FilesMailbox(files)
    backend = cfg["backend"]
    if backend == "imap":
        return ImapMailbox(cfg)
    if backend == "gmail_api":
        return GmailApiMailbox(cfg, token_dir)
    if backend == "files":
        return FilesMailbox([Path(p).expanduser() for p in cfg.get("files", [])])
    raise MailboxError(f"Unknown [email] backend '{backend}'. Use imap, gmail_api or files.")
