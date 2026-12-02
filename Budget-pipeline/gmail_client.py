"""Read messages from one Gmail label using OAuth 2.0."""

from __future__ import annotations

import base64
import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from email.message import EmailMessage as MimeEmailMessage
from pathlib import Path
from typing import Iterator

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build


SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
]


@dataclass(frozen=True)
class GmailMessage:
    message_id: str
    received_at: str
    body_text: str


def _decode_body_data(data: str) -> str:
    padded = data + "=" * (-len(data) % 4)
    raw = base64.urlsafe_b64decode(padded.encode("ascii"))
    return raw.decode("utf-8", errors="replace")


def _walk_parts(payload: dict) -> Iterator[dict]:
    yield payload
    for part in payload.get("parts", []):
        yield from _walk_parts(part)


def _html_to_text(html: str) -> str:
    from html.parser import HTMLParser

    class TextExtractor(HTMLParser):
        def __init__(self) -> None:
            super().__init__(convert_charrefs=True)
            self.parts: list[str] = []
            self.hidden_depth = 0

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            if tag in {"script", "style"}:
                self.hidden_depth += 1
            elif tag in {"br", "p", "div", "tr", "li"}:
                self.parts.append("\n")

        def handle_endtag(self, tag: str) -> None:
            if tag in {"script", "style"} and self.hidden_depth:
                self.hidden_depth -= 1
            elif tag in {"p", "div", "tr", "li"}:
                self.parts.append("\n")

        def handle_data(self, data: str) -> None:
            if not self.hidden_depth:
                self.parts.append(data)

    extractor = TextExtractor()
    extractor.feed(html)
    lines = [" ".join(line.split()) for line in "".join(extractor.parts).splitlines()]
    return "\n".join(line for line in lines if line)


def _message_body(payload: dict) -> str:
    plain_parts = []
    html_parts = []
    for part in _walk_parts(payload):
        data = part.get("body", {}).get("data")
        if not data:
            continue
        decoded = _decode_body_data(data)
        mime_type = part.get("mimeType", "").lower()
        if mime_type == "text/plain":
            plain_parts.append(decoded)
        elif mime_type == "text/html":
            html_parts.append(decoded)
    if plain_parts:
        return "\n".join(plain_parts).strip()
    if html_parts:
        return "\n".join(_html_to_text(part) for part in html_parts).strip()
    return ""


def _message_from_api(message: dict) -> GmailMessage:
    payload = message.get("payload", {})
    timestamp_ms = int(message.get("internalDate", "0"))
    received_at = datetime.fromtimestamp(timestamp_ms / 1000, timezone.utc).isoformat()
    return GmailMessage(
        message_id=message["id"],
        received_at=received_at,
        body_text=_message_body(payload) or message.get("snippet", ""),
    )


class GmailLabelReader:
    def __init__(self, gmail_config: dict, config_dir: Path, authorize: bool = False):
        credentials_path = _resolve_path(config_dir, gmail_config.get("credentials_file", "credentials.json"))
        token_path = _resolve_path(config_dir, gmail_config.get("token_file", "token.json"))
        credentials = self._credentials(credentials_path, token_path, authorize)
        self.service = build("gmail", "v1", credentials=credentials, cache_discovery=False)
        self.label_name = gmail_config.get("label_name", "").strip()
        self.label_id = gmail_config.get("label_id", "").strip()
        if not self.label_id and not self.label_name:
            raise ValueError("Set gmail.label_name or gmail.label_id in the config")

    @staticmethod
    def _credentials(credentials_path: Path, token_path: Path, authorize: bool) -> Credentials:
        credentials = None
        if token_path.is_file() and not authorize:
            try:
                token_info = json.loads(token_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise RuntimeError(f"Could not read OAuth token file: {token_path}") from exc
            granted_scopes = set(token_info.get("scopes", []))
            missing_scopes = set(SCOPES) - granted_scopes
            if missing_scopes:
                raise RuntimeError(
                    "OAuth permissions changed. Run 'python job.py authorize' again to grant "
                    "Gmail read and send access."
                )
            credentials = Credentials.from_authorized_user_file(str(token_path), SCOPES)

        if credentials and credentials.expired and credentials.refresh_token:
            credentials.refresh(Request())
        elif not credentials or not credentials.valid:
            if not authorize:
                raise RuntimeError(
                    "OAuth token is missing or invalid. Run 'python job.py authorize' once first."
                )
            if not credentials_path.is_file():
                raise FileNotFoundError(f"OAuth client file not found: {credentials_path}")
            flow = InstalledAppFlow.from_client_secrets_file(str(credentials_path), SCOPES)
            credentials = flow.run_local_server(port=0, open_browser=True)

        if credentials is None:
            raise RuntimeError("Could not obtain Gmail OAuth credentials")
        if token_path.is_file() or authorize or credentials.valid:
            token_path.parent.mkdir(parents=True, exist_ok=True)
            current_umask = os.umask(0o077)
            try:
                token_path.write_text(credentials.to_json(), encoding="utf-8")
            finally:
                os.umask(current_umask)
        return credentials

    def _find_label_id(self) -> str:
        if self.label_id:
            return self.label_id
        response = self.service.users().labels().list(userId="me").execute()
        matches = [
            label["id"] for label in response.get("labels", [])
            if label.get("name") == self.label_name
        ]
        if not matches:
            raise ValueError(f"Gmail label not found: {self.label_name}")
        if len(matches) > 1:
            raise ValueError(f"More than one Gmail label is named {self.label_name!r}; configure label_id")
        return matches[0]

    def messages(self) -> Iterator[GmailMessage]:
        label_id = self._find_label_id()
        page_token = None
        while True:
            response = self.service.users().messages().list(
                userId="me",
                labelIds=[label_id],
                maxResults=500,
                pageToken=page_token,
            ).execute()
            for summary in response.get("messages", []):
                full_message = self.service.users().messages().get(
                    userId="me", id=summary["id"], format="full"
                ).execute()
                yield _message_from_api(full_message)
            page_token = response.get("nextPageToken")
            if not page_token:
                break

    def send_to_self(self, subject: str, body: str) -> None:
        email_address = self.service.users().getProfile(userId="me").execute()["emailAddress"]
        message = MimeEmailMessage()
        message["To"] = email_address
        message["From"] = email_address
        message["Subject"] = subject
        message.set_content(body)
        encoded_message = base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")
        self.service.users().messages().send(
            userId="me", body={"raw": encoded_message}
        ).execute()


def _resolve_path(config_dir: Path, value: str) -> Path:
    path = Path(value).expanduser()
    return path.resolve() if path.is_absolute() else (config_dir / path).resolve()
