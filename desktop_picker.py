"""Single-use loopback Google Picker page for an existing Drive folder grant."""
import json
import os
import secrets
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


def select_folder(creds, expected):
    key = os.getenv("CORPUS_PICKER_KEY")
    config = Path.home()/".config"/"ytcorpus"/"picker-key.txt"
    if not key and config.is_file():
        key = config.read_text().strip()
    if not key:
        raise ValueError("First access to this folder needs CORPUS_PICKER_KEY. See README.md.")
    app_id = creds.client_id.split("-")[0]
    nonce = "/" + secrets.token_urlsafe(32)
    outcome = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path != nonce:
                self.send_error(404)
                return
            options = json.dumps([creds.token, key, app_id, expected]).replace("<", "\\u003c")
            page = """<!doctype html><meta name="referrer" content="no-referrer">
<title>Choose the destination folder</title><p>Select the destination folder for Corpus Compiler.</p>
<script src="https://apis.google.com/js/api.js"></script><script>
const [token,key,app,folder]=OPTIONS;
gapi.load('picker',()=>{
 const view=new google.picker.DocsView(google.picker.ViewId.FOLDERS)
   .setIncludeFolders(true).setSelectFolderEnabled(true);
 new google.picker.PickerBuilder().setOrigin(location.origin).setOAuthToken(token)
 .setDeveloperKey(key).setAppId(app).addView(view).setCallback(async data=>{
 if(data.action==='picked'||data.action==='cancel'){
 const id=data.docs?.[0]?.id||'';
 await fetch(location.pathname,{method:'POST',body:id});
 document.body.textContent=id===folder?'Folder selected. Return to Corpus Compiler.':'Selection did not match. Return to Corpus Compiler.';
 }}).build().setVisible(true);
});</script>""".replace("OPTIONS", options)
            self.send_response(200)
            self.send_header("Content-Type","text/html; charset=utf-8")
            self.send_header("Cache-Control","no-store")
            self.end_headers()
            self.wfile.write(page.encode())

        def do_POST(self):
            if self.path != nonce or self.headers.get("Origin") != origin:
                self.send_error(403)
                return
            size = int(self.headers.get("Content-Length",0))
            if not 0 <= size <= 256:
                self.send_error(400)
                return
            outcome.append(self.rfile.read(size).decode() == expected)
            self.send_response(204)
            self.end_headers()

    with HTTPServer(("127.0.0.1",0),Handler) as server:
        origin=f"http://127.0.0.1:{server.server_port}"
        server.timeout=1
        webbrowser.open(origin+nonce)
        deadline=time.monotonic()+180
        while not outcome and time.monotonic()<deadline:
            server.handle_request()
    if not outcome or not outcome[0]:
        raise ValueError("Folder selection cancelled, timed out, or differed from the pasted link.")
