# GoogleDocsExporter

Bulk export Google Docs from Google Drive using the Drive API.

- Exports each Google Doc to one or more formats (`markdown`, `docx`, `pdf`, `htmlzip`)
- Supports bulk listing with Drive query filters
- Handles large export failures cleanly (`exportSizeLimitExceeded`)
- Produces run manifests and a dedicated `too_large.json` report

## Why this name

Using `GoogleDocsExporter` (not `GoogleDocumentsExporter`) keeps the folder/repo name shorter and easier to type while still being clear.

## Requirements

- Python 3.10+
- A Google Cloud project with:
  - Google Drive API enabled
  - OAuth consent screen configured
  - OAuth client type: **Desktop app**

## Setup

1. Clone this repository.
2. Create and activate a virtual environment.
3. Install dependencies.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## How to get OAuth Desktop client JSON

1. Open Google Cloud Console: `https://console.cloud.google.com/`
2. Select or create a project.
3. Enable Drive API:
   - `APIs & Services` -> `Library` -> `Google Drive API` -> `Enable`
4. Configure consent screen:
   - `APIs & Services` -> `OAuth consent screen`
   - Choose `External` (or `Internal` for Workspace org)
   - Fill required app fields
   - If app is in Testing, add your Google account under `Test users`
5. Create OAuth client:
   - `APIs & Services` -> `Credentials` -> `Create Credentials` -> `OAuth client ID`
   - Application type: `Desktop app`
6. Download the client JSON file.
7. Save it in this project as `credentials.json`.

On first run, the script opens a browser for consent and writes `token.json` locally.

## Usage

Basic export (`markdown` + `docx`):

```bash
python google_docs_bulk_export.py \
  --credentials credentials.json \
  --token token.json \
  --out google_docs_export \
  --formats markdown,docx \
  --skip-existing
```

Export only docs matching a Drive query:

```bash
python google_docs_bulk_export.py \
  --credentials credentials.json \
  --token token.json \
  --query "name contains 'Project'" \
  --formats markdown
```

Helpful flags:

- `--folder-id <id>`: export docs directly in one folder
- `--limit <n>`: limit number of docs processed
- `--my-drive-only`: disable shared drive listing
- `--formats all`: export all supported formats

## Output files

The output directory contains:

- format subfolders (for example `markdown/`, `docx/`)
- `manifest-<timestamp>.json`: full run records
- `too_large.json`: docs that hit Drive export size limit

## 403 exportSizeLimitExceeded

Drive API `files.export` has a response size limit. Large docs may return:

- HTTP 403
- reason `exportSizeLimitExceeded`

This tool does not retry that case and records it under `too_large.json`.

## Security

Never commit these files:

- `credentials.json`
- `token.json`
- export outputs that may contain document metadata/links

This repository `.gitignore` excludes these by default.

## Tests

```bash
python -m unittest test_google_docs_bulk_export.py -v
```
