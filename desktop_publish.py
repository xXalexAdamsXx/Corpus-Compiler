"""Publish a portable snapshot. Authorization happens only after Publish."""
import csv
import hashlib
import json
import os
import re
from pathlib import Path

from pipeline import _digest, read_json, _safe_title, counted


def credentials():
    import keyring
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request
    from google_auth_oauthlib.flow import InstalledAppFlow

    scopes = ["https://www.googleapis.com/auth/drive.file"]
    saved = keyring.get_password("YTCorpusCompiler", "google")
    creds = Credentials.from_authorized_user_info(json.loads(saved), scopes) if saved else None
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
    if not creds or not creds.valid:
        config = Path(os.environ.get("CORPUS_GOOGLE_CLIENT", "~/.config/ytcorpus/client.json")).expanduser()
        if not config.exists():
            raise ValueError(f"Save a Google Desktop OAuth client JSON at {config} to publish.")
        flow = InstalledAppFlow.from_client_secrets_file(str(config), scopes=scopes, autogenerate_code_verifier=True)
        creds = flow.run_local_server(port=0)
    keyring.set_password("YTCorpusCompiler", "google", creds.to_json())
    return creds


class GoogleDrivePublisher:
    def publish(self, corpus, folder_url, progress=print, *, on_count=None):
        from googleapiclient.discovery import build
        from googleapiclient.http import MediaFileUpload
        match = re.fullmatch(r"https://drive\.google\.com/drive/(?:u/\d+/)?folders/([\w-]+)/?(?:\?[^#]*)?", folder_url.strip())
        if not match:
            raise ValueError("Paste a Google Drive folder link.")
        destination = match[1]
        manifest = read_json(corpus / "manifest.json", {})
        recordings = manifest["recordings"]
        creds = credentials()
        drive = build("drive", "v3", credentials=creds).files()
        sheets = build("sheets", "v4", credentials=creds).spreadsheets()
        from googleapiclient.errors import HttpError
        def folder_metadata():
            return drive.get(fileId=destination, fields="mimeType,capabilities/canAddChildren",
                             supportsAllDrives=True).execute()
        try:
            parent = folder_metadata()
        except HttpError as exc:
            if exc.resp.status not in (403, 404):
                raise
            from desktop_picker import select_folder
            select_folder(creds, destination)
            parent = folder_metadata()
        folder_type = "application/vnd.google-apps.folder"
        if parent["mimeType"] != folder_type or not parent["capabilities"]["canAddChildren"]:
            raise ValueError("Choose a writable Drive folder.")
        inventory = {corpus / "manifest.json"}
        for rec in recordings:
            table = corpus / rec["csv"]
            inventory.update([table, table.parent / "audio.wav"])
            for name in ("original.wav", "predictions.json"):
                if (table.parent / name).is_file():
                    inventory.add(table.parent / name)
            with table.open(encoding="utf-8-sig", newline="") as handle:
                inventory.update(table.parent / row["audio_slice_path"] for row in csv.DictReader(handle))
        files = sorted(inventory)
        if any(not p.resolve().is_relative_to(corpus.resolve()) or ".." in p.parts for p in files):
            raise ValueError("A corpus file points outside the export folder.")
        total = len(files) + len(recordings) + 1
        if on_count:
            on_count(0, total, "items")
        fingerprint = hashlib.sha256()
        for p in files:
            fingerprint.update(json.dumps([str(p.relative_to(corpus)), _digest(p)]).encode())
        snapshot = fingerprint.hexdigest()

        def ensure(parent_id, name, kind, key, path=None):
            tag = hashlib.sha256((snapshot + key).encode()).hexdigest()
            query = f"'{parent_id}' in parents and trashed=false and appProperties has {{ key='corpusKey' and value='{tag}' }}"
            found = drive.list(q=query, fields="files(id)", supportsAllDrives=True, includeItemsFromAllDrives=True).execute()["files"]
            if found:
                return found[0]["id"]
            body = dict(name=name, mimeType=kind, parents=[parent_id], appProperties={"corpusKey": tag})
            media = MediaFileUpload(str(path), mimetype=kind, resumable=True) if path else None
            return drive.create(body=body, media_body=media, fields="id", supportsAllDrives=True).execute()["id"]

        root = ensure(destination, corpus.name + "-" + snapshot[:8], folder_type, "/")
        ids = {corpus: root}
        for p in counted(files, total, "items", on_count):
            progress("Uploading " + p.name)
            for directory in reversed(p.parents):
                if directory.is_relative_to(corpus) and directory not in ids:
                    ids[directory] = ensure(ids[directory.parent], directory.name, folder_type, str(directory.relative_to(corpus)))
            kind = {".wav": "audio/wav", ".csv": "text/csv", ".json": "application/json"}[p.suffix]
            ids[p] = ensure(ids[p.parent], p.name, kind, str(p.relative_to(corpus)), p)
        book = ensure(root, corpus.name, "application/vnd.google-apps.spreadsheet", "@book")
        props = drive.get(fileId=book, fields="appProperties", supportsAllDrives=True).execute()["appProperties"]
        book_url = "https://docs.google.com/spreadsheets/d/" + book
        if props.get("complete") != "yes":
            tabs = sheets.get(spreadsheetId=book, fields="sheets(properties(sheetId,title))").execute()["sheets"]
            by_id = {t["properties"]["sheetId"]: t["properties"]["title"] for t in tabs}
            for i, rec in enumerate(counted(recordings, total, "items", on_count, len(files)), 1):
                progress("Writing worksheet for " + rec["title"])
                title = f"{i} " + re.sub(r"[\[\]*?:/\\]", "-", _safe_title(rec["title"]))[:85]
                if i not in by_id:
                    sheets.batchUpdate(spreadsheetId=book, body={"requests":[{"addSheet":{"properties":{"title":title,"sheetId":i}}}]}).execute()
                else:
                    title = by_id[i]
                path = corpus / rec["csv"]
                with path.open(newline="", encoding="utf-8-sig") as f:
                    reader = csv.DictReader(f)
                    fields = reader.fieldnames
                    values = [["audio_slice_url" if k == "audio_slice_path" else k for k in fields]]
                    for row in reader:
                        clip = path.parent / row["audio_slice_path"]
                        row["audio_slice_path"] = "https://drive.google.com/open?id=" + ids[clip]
                        for k in ("start_seconds", "end_seconds"):
                            row[k] = float(row[k])
                        values.append([row[k] for k in fields])
                sheets.values().update(spreadsheetId=book, range="'"+title.replace("'","''")+"'!A1",
                                       valueInputOption="RAW", body={"values":values}).execute()
            if 0 in by_id and recordings:
                sheets.batchUpdate(spreadsheetId=book, body={"requests":[{"deleteSheet":{"sheetId":0}}]}).execute()
            drive.update(fileId=book, body={"appProperties":dict(props, complete="yes")}, supportsAllDrives=True).execute()
        if on_count:
            on_count(total, total, "items")
        return {"folder":"https://drive.google.com/drive/folders/"+root, "sheet":book_url}
