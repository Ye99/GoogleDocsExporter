#!/usr/bin/env python3

from __future__ import annotations

import argparse
import io
import json
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaIoBaseDownload

SCOPES = ["https://www.googleapis.com/auth/drive.readonly"]
GOOGLE_DOC_MIME = "application/vnd.google-apps.document"


@dataclass(frozen=True)
class ExportTarget:
    key: str
    mime_type: str
    extension: str


EXPORT_TARGETS = {
    "markdown": ExportTarget("markdown", "text/markdown", "md"),
    "docx": ExportTarget(
        "docx",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "docx",
    ),
    "pdf": ExportTarget("pdf", "application/pdf", "pdf"),
    "htmlzip": ExportTarget("htmlzip", "application/zip", "zip"),
}


class ExportTooLargeError(Exception):
    def __init__(self, http_error: HttpError, details: dict):
        self.http_error = http_error
        self.details = details
        super().__init__(details.get("message") or str(http_error))


def classify_http_error(exc) -> dict:
    status = getattr(getattr(exc, "resp", None), "status", None)
    reason = ""
    message = ""

    payload = getattr(exc, "content", None)
    if payload:
        try:
            if isinstance(payload, bytes):
                payload_text = payload.decode("utf-8", errors="replace")
            else:
                payload_text = str(payload)
            data = json.loads(payload_text)
            if isinstance(data, dict):
                error_obj = data.get("error", {})
                if isinstance(error_obj, dict):
                    errors = error_obj.get("errors", [])
                    if errors and isinstance(errors, list):
                        first = errors[0]
                        if isinstance(first, dict):
                            reason = first.get("reason", "")
                            message = first.get("message", "")
                    if not message:
                        message = error_obj.get("message", "")
        except Exception:
            pass

    too_large = reason == "exportSizeLimitExceeded"
    retryable_status = status in {429, 500, 502, 503, 504}
    retryable_403_reasons = {
        "rateLimitExceeded",
        "userRateLimitExceeded",
        "backendError",
        "internalError",
        "quotaExceeded",
    }
    retryable_403 = status == 403 and reason in retryable_403_reasons
    retryable = retryable_status or retryable_403

    return {
        "status": status,
        "reason": reason,
        "message": message,
        "too_large": too_large,
        "retryable": retryable,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Bulk export Google Docs to Markdown and archival formats."
    )
    parser.add_argument(
        "--credentials",
        default="credentials.json",
        help="OAuth client JSON from Google Cloud (Desktop app).",
    )
    parser.add_argument(
        "--token",
        default="token.json",
        help="Cached user token JSON created after first login.",
    )
    parser.add_argument(
        "--out",
        default="google_docs_export",
        help="Output directory.",
    )
    parser.add_argument(
        "--formats",
        default="markdown,docx",
        help="Comma-separated: markdown,docx,pdf,htmlzip,all",
    )
    parser.add_argument(
        "--query",
        default="",
        help="Extra Drive query filter (combined with document MIME query).",
    )
    parser.add_argument(
        "--folder-id",
        default="",
        help="Only export docs directly inside this folder ID.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=0,
        help="Max number of docs to export (0 = no limit).",
    )
    parser.add_argument(
        "--page-size",
        type=int,
        default=100,
        help="Drive list page size.",
    )
    parser.add_argument(
        "--skip-existing",
        action="store_true",
        help="Skip file if target output path already exists.",
    )
    parser.add_argument(
        "--my-drive-only",
        action="store_true",
        help="Disable shared drive listing.",
    )
    return parser.parse_args()


def parse_formats(value: str) -> list[ExportTarget]:
    raw = [item.strip().lower() for item in value.split(",") if item.strip()]
    if not raw:
        raise SystemExit("No formats provided.")

    if "all" in raw:
        keys = list(EXPORT_TARGETS.keys())
    else:
        unknown = [item for item in raw if item not in EXPORT_TARGETS]
        if unknown:
            supported = ", ".join(sorted(EXPORT_TARGETS.keys()))
            raise SystemExit(
                f"Unsupported format(s): {', '.join(unknown)}. Supported: {supported}, all"
            )
        keys = raw

    ordered_unique: list[str] = []
    for key in keys:
        if key not in ordered_unique:
            ordered_unique.append(key)
    return [EXPORT_TARGETS[key] for key in ordered_unique]


def safe_name(name: str) -> str:
    cleaned = re.sub(r"[\\/:*?\"<>|]+", "_", name)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    return cleaned or "untitled"


def load_credentials(credentials_path: Path, token_path: Path) -> Credentials:
    creds = None
    if token_path.exists():
        creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not credentials_path.exists():
                raise SystemExit(
                    "Missing credentials file. Put OAuth Desktop client JSON at "
                    f"{credentials_path} or pass --credentials <path>."
                )
            flow = InstalledAppFlow.from_client_secrets_file(
                str(credentials_path), SCOPES
            )
            creds = flow.run_local_server(port=0)
        token_path.write_text(creds.to_json(), encoding="utf-8")
    return creds


def list_google_docs(
    service,
    *,
    extra_query: str,
    folder_id: str,
    page_size: int,
    limit: int,
    include_all_drives: bool,
):
    query_parts = [f"mimeType='{GOOGLE_DOC_MIME}'", "trashed=false"]
    if folder_id:
        query_parts.append(f"'{folder_id}' in parents")
    if extra_query:
        query_parts.append(f"({extra_query})")
    query = " and ".join(query_parts)

    request_kwargs = {
        "q": query,
        "fields": "nextPageToken, files(id,name,modifiedTime,webViewLink)",
        "orderBy": "modifiedTime desc",
        "pageSize": page_size,
    }
    if include_all_drives:
        request_kwargs["includeItemsFromAllDrives"] = True
        request_kwargs["supportsAllDrives"] = True

    count = 0
    page_token = None
    while True:
        request_kwargs["pageToken"] = page_token
        response = service.files().list(**request_kwargs).execute()
        files = response.get("files", [])
        for item in files:
            yield item
            count += 1
            if limit and count >= limit:
                return
        page_token = response.get("nextPageToken")
        if not page_token:
            return


def export_bytes_with_retry(
    service,
    *,
    file_id: str,
    mime_type: str,
    max_attempts: int = 5,
) -> bytes:
    attempt = 0
    while True:
        attempt += 1
        try:
            request = service.files().export_media(fileId=file_id, mimeType=mime_type)
            buffer = io.BytesIO()
            downloader = MediaIoBaseDownload(buffer, request, chunksize=1024 * 1024)
            done = False
            while not done:
                _, done = downloader.next_chunk()
            return buffer.getvalue()
        except HttpError as exc:
            details = classify_http_error(exc)
            if details["too_large"]:
                raise ExportTooLargeError(exc, details) from exc
            if not details["retryable"] or attempt >= max_attempts:
                raise
            sleep_seconds = 2 ** (attempt - 1)
            reason = details["reason"] or "unknown"
            print(
                f"  attempt {attempt}/{max_attempts} failed — HTTP {details['status']} ({reason}), retrying in {sleep_seconds}s"
            )
            time.sleep(sleep_seconds)


def main() -> int:
    args = parse_args()
    targets = parse_formats(args.formats)
    out_dir = Path(args.out).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    credentials_path = Path(args.credentials).expanduser().resolve()
    token_path = Path(args.token).expanduser().resolve()

    creds = load_credentials(credentials_path, token_path)
    service = build("drive", "v3", credentials=creds)

    include_all_drives = not args.my_drive_only
    docs_iter = list_google_docs(
        service,
        extra_query=args.query,
        folder_id=args.folder_id,
        page_size=args.page_size,
        limit=args.limit,
        include_all_drives=include_all_drives,
    )

    stats = {
        "docs_seen": 0,
        "exports_ok": 0,
        "exports_failed": 0,
        "exports_skipped": 0,
        "exports_too_large": 0,
    }
    records: list[dict] = []
    too_large_map: dict[str, dict] = {}

    for doc in docs_iter:
        stats["docs_seen"] += 1
        doc_id = doc["id"]
        doc_name = doc.get("name", "untitled")
        print(f"[{stats['docs_seen']}] {doc_name} ({doc_id})")

        for target in targets:
            target_dir = out_dir / target.key
            target_dir.mkdir(parents=True, exist_ok=True)
            out_name = f"{safe_name(doc_name)}--{doc_id}.{target.extension}"
            out_path = target_dir / out_name

            record = {
                "doc_id": doc_id,
                "doc_name": doc_name,
                "web_view_link": doc.get("webViewLink"),
                "modified_time": doc.get("modifiedTime"),
                "format": target.key,
                "mime_type": target.mime_type,
                "output": str(out_path),
                "status": "",
                "error": "",
                "error_reason": "",
                "bytes": 0,
            }

            if args.skip_existing and out_path.exists():
                stats["exports_skipped"] += 1
                record["status"] = "skipped"
                records.append(record)
                print(f"  - {target.key}: skipped (exists)")
                continue

            try:
                payload = export_bytes_with_retry(
                    service,
                    file_id=doc_id,
                    mime_type=target.mime_type,
                )
                out_path.write_bytes(payload)
                stats["exports_ok"] += 1
                record["status"] = "ok"
                record["bytes"] = len(payload)
                records.append(record)
                print(f"  - {target.key}: ok ({len(payload)} bytes)")
            except ExportTooLargeError as exc:
                stats["exports_too_large"] += 1
                record["status"] = "too_large"
                record["error"] = str(exc.http_error)
                record["error_reason"] = exc.details.get("reason", "")
                records.append(record)

                if doc_id not in too_large_map:
                    too_large_map[doc_id] = {
                        "doc_id": doc_id,
                        "doc_name": doc_name,
                        "web_view_link": doc.get("webViewLink"),
                        "formats": [],
                        "reasons": [],
                    }
                if target.key not in too_large_map[doc_id]["formats"]:
                    too_large_map[doc_id]["formats"].append(target.key)
                reason = exc.details.get("reason", "")
                if reason and reason not in too_large_map[doc_id]["reasons"]:
                    too_large_map[doc_id]["reasons"].append(reason)

                print(
                    f"  - {target.key}: too_large ({exc.details.get('reason', 'export too large')})"
                )
            except HttpError as exc:
                details = classify_http_error(exc)
                stats["exports_failed"] += 1
                record["status"] = "failed"
                record["error"] = str(exc)
                record["error_reason"] = details.get("reason", "")
                records.append(record)
                print(f"  - {target.key}: failed ({exc})")

    too_large_docs = sorted(
        too_large_map.values(),
        key=lambda item: (item["doc_name"] or "").lower(),
    )
    too_large_report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "count": len(too_large_docs),
        "docs": too_large_docs,
    }
    too_large_path = out_dir / "too_large.json"
    too_large_path.write_text(json.dumps(too_large_report, indent=2), encoding="utf-8")

    manifest = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "config": {
            "out_dir": str(out_dir),
            "formats": [target.key for target in targets],
            "query": args.query,
            "folder_id": args.folder_id,
            "limit": args.limit,
            "my_drive_only": args.my_drive_only,
            "page_size": args.page_size,
            "skip_existing": args.skip_existing,
        },
        "stats": stats,
        "records": records,
    }
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    manifest_path = out_dir / f"manifest-{stamp}.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    print("\nDone.")
    print(f"docs seen      : {stats['docs_seen']}")
    print(f"exports ok     : {stats['exports_ok']}")
    print(f"exports failed : {stats['exports_failed']}")
    print(f"exports skipped: {stats['exports_skipped']}")
    print(f"exports too_large: {stats['exports_too_large']}")
    print(f"manifest       : {manifest_path}")
    print(f"too_large report: {too_large_path}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\nInterrupted.")
        raise SystemExit(130)
