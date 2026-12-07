#!/usr/bin/env python3
"""Launch the Corpus Compiler terminal-launched interface."""
import os
import queue
import subprocess
import sys
import traceback
import threading
import time
from pathlib import Path
from tkinter import Tk, StringVar, filedialog, messagebox, ttk
from uuid import uuid4

from pipeline import (CorpusBuilder, transcribe, sync_annotation_progress, VoiceIsolator,
                             YtDownloader, _write_json, import_audio, read_json)
from excel_export import export_workbook

STEPS = ("Download or import audio", "Isolate vocals", "Build corpus",
         "Generate phone transcription", "Transcribe language", "Export Excel workbook")
ORDER = (0, 1, 2, 4, 3, 5)


class Stopped(Exception):
    pass


def reveal(path):
    if sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    elif os.name == "nt":
        os.startfile(path)
    else:
        subprocess.Popen(["xdg-open", str(path)])


class Desktop:
    def __init__(self, root):
        self.root = root
        root.title("Corpus Compiler")
        self.project = None
        self.state = {}
        self.files = ()
        self.events = queue.Queue()
        self.stop = threading.Event()
        self.busy = False
        self.active_step = None
        self.started_at = 0
        panel = ttk.Frame(root, padding=18)
        panel.pack(fill="both", expand=True)
        panel.columnconfigure(1, weight=1)
        self.mode = StringVar(value="Demo")
        self.project_name = StringVar(value="Choose a project folder to begin")
        self.message = StringVar(value="Ready")
        ttk.Label(panel, text="Corpus Compiler", font=("", 20, "bold")).grid(row=0, column=0, sticky="w")
        for i, name in enumerate(("Demo", "One-shot"), 1):
            ttk.Radiobutton(panel, text=name, value=name, variable=self.mode, command=self.refresh).grid(row=0, column=i)
        self.select = ttk.Button(panel, text="Open project folder…", command=self.choose)
        self.select.grid(row=1,column=0,sticky="w")
        ttk.Label(panel, textvariable=self.project_name).grid(row=1,column=1,columnspan=2,sticky="w")
        self.defaults = {}
        self.settings = {}
        self.entries = []
        for row,(key,label,value) in enumerate([("url","YouTube link",""),("pause","Minimum silence (ms)","600"),
                         ("language","Language hint (optional)","")],2):
            ttk.Label(panel,text=label).grid(row=row,column=0,sticky="w")
            self.defaults[key] = value
            var = self.settings[key] = StringVar(value=value)
            entry = ttk.Entry(panel,textvariable=var,width=48)
            entry.grid(row=row,column=1,columnspan=2,sticky="ew")
            self.entries.append(entry)
        self.pickers = []
        for row, (key, label) in enumerate((("language_model", "Language transcription model"),
                                            ("phone_model", "Phonemic transcription model")), 6):
            self.defaults[key] = ""
            self.settings[key] = StringVar()
            ttk.Label(panel, text=label).grid(row=row, column=0, sticky="w")
            entry = ttk.Entry(panel, textvariable=self.settings[key])
            entry.grid(row=row, column=1, columnspan=2, sticky="ew")
            self.entries.append(entry)
            button = ttk.Button(panel, text="Model file…", command=lambda k=key: self.pick_model(k))
            button.grid(row=row, column=3)
            self.pickers.append(button)
            directory = ttk.Button(panel, text="Model folder…", command=lambda k=key: self.pick_model(k, True))
            directory.grid(row=row,column=4)
            preview = ttk.Button(panel, text="Test model…", command=lambda k=key:self.test_model(k))
            preview.grid(row=row,column=5)
            self.pickers.extend((directory, preview))
        self.defaults["phone_format"] = "IPA"
        self.settings["phone_format"] = StringVar(value="IPA")
        ttk.Label(panel, text="Phone model output").grid(row=8, column=2)
        self.format_box = ttk.Combobox(panel, textvariable=self.settings["phone_format"],
                                       values=("IPA", "X-SAMPA"), state="readonly", width=10)
        self.format_box.grid(row=8, column=3)
        self.bars, self.count_labels = [], []
        self.importer = ttk.Button(panel,text="Choose local audio…",command=self.pick)
        self.importer.grid(row=8,column=0,sticky="w")
        self.run = ttk.Button(panel,text="Run one-shot",command=lambda:self.start(None))
        self.run.grid(row=8,column=1,sticky="w")
        self.buttons, self.lights = [], []
        for i, label in enumerate(STEPS):
            light = ttk.Label(panel,text="□ Ready")
            light.grid(row=9+i,column=0,sticky="w")
            button = ttk.Button(panel,text=label,command=lambda n=i:self.start(n))
            button.grid(row=9+i,column=1,columnspan=2,sticky="ew",pady=2)
            bar = ttk.Progressbar(panel, length=120, mode="determinate")
            bar.grid(row=9+i, column=3, sticky="ew", padx=8)
            count = ttk.Label(panel, width=19)
            count.grid(row=9+i, column=4, sticky="w")
            self.bars.append(bar)
            self.count_labels.append(count)
            self.buttons.append(button)
            self.lights.append(light)
        ttk.Label(panel,textvariable=self.message,wraplength=560).grid(row=15,column=0,columnspan=5,sticky="w")
        ttk.Button(panel,text="Open outputs",command=self.outputs).grid(row=16,column=0)
        ttk.Button(panel,text="Stop after current item",command=self.stop.set).grid(row=16,column=1)
        self.open_excel = ttk.Button(panel, text="Open workbook", command=self.open_workbook)
        self.open_excel.grid(row=16, column=2)
        self.settings["language"].trace_add("write", lambda *_: self.refresh())
        root.protocol("WM_DELETE_WINDOW",self.close)
        self.refresh()
        root.after(120,self.poll)

    def choose(self):
        folder = filedialog.askdirectory()
        if folder:
            self.project = Path(folder)
            self.state = read_json(self.project/"corpus-session.json",{})
            if not self.state and (self.project/"manifest.json").exists():
                manifest = read_json(self.project/"manifest.json", {})
                if isinstance(manifest.get("recordings"),list):
                    self.state={"corpus":".","done":[2]}
            if 2 in self.state.get("done", []):
                try:
                    sync_annotation_progress(self.project / self.state["corpus"], self.state)
                except (OSError, ValueError, KeyError) as exc:
                    messagebox.showerror("Cannot read corpus progress", str(exc))
            workbook = self.workbook_path()
            if 5 in self.state.get("done", []) and not (workbook and workbook.is_file()):
                self.state["done"].remove(5)
                self.state.get("counts", {}).pop("5", None)
            self.files = self.state.get("files", [])
            saved = self.state.get("settings", {})
            for key, default in self.defaults.items():
                if key == "language_model" and saved.get("engine") == "Local model":
                    default = saved.get("model_path", "")
                self.settings[key].set(saved.get(key, default))
            self.project_name.set(self.project.name)
            self.refresh()

    def pick_model(self, key, directory=False):
        if directory:
            selection = filedialog.askdirectory(title="Choose model folder")
        else:
            selection = filedialog.askopenfilename(title="Choose model file",
                filetypes=[("Model weights", ("*.onnx", "*.bin", "*.safetensors")), ("All files", "*")])
        if selection:
            from local_asr import inspect_model
            try:
                inspect_model(selection, phonemic=key == "phone_model")
            except ValueError as exc:
                messagebox.showerror("Model file", str(exc))
                return
            self.settings[key].set(selection)

    def test_model(self, key):
        from local_asr import inspect_model, LocalRecognizer
        phone = key == "phone_model"
        try:
            folder, runtime = inspect_model(self.settings[key].get(), phonemic=phone)
        except ValueError as exc:
            messagebox.showerror("Model selection", str(exc))
            return
        clip = filedialog.askopenfilename(title="Test on a WAV clip", filetypes=[("WAV audio", "*.wav")])
        if not clip:
            return
        language = self.settings["language"].get()
        label = self.settings["phone_format"].get() if phone else "Language"
        def preview():
            try:
                model = LocalRecognizer(folder, runtime, language)
                self.events.put(("preview", (label, model.transcribe(clip))))
            except Exception as exc:
                self.events.put(("error",str(exc)))
            finally:
                self.events.put(("idle",None))
        self.busy = True
        self.message.set("Testing model on " + Path(clip).name)
        self.refresh()
        threading.Thread(target=preview, daemon=True).start()

    def pick(self):
        files = filedialog.askopenfilenames(title="Choose source audio")
        if files:
            self.files = files
            self.settings["url"].set("")
            self.message.set(f"{len(files)} audio files selected")

    def outputs(self):
        if self.project:
            dest = self.project/self.state.get("corpus","")
            reveal(dest if dest.exists() else self.project)

    def workbook_path(self):
        if self.project and self.state.get("corpus"):
            return self.project / self.state["corpus"] / "Corpus.xlsx"

    def open_workbook(self):
        path = self.workbook_path()
        if path and path.is_file():
            reveal(path)

    def show_count(self, i):
        bar = self.bars[i]
        saved = self.state.get("counts", {}).get(str(i))
        complete = i in self.state.get("done", [])
        if self.active_step == i and saved is None:
            if str(bar.cget("mode")) != "indeterminate":
                bar.configure(mode="indeterminate")
                bar.start()
            label = f"Waiting · {int(time.monotonic()-self.started_at)} s"
        else:
            if str(bar.cget("mode")) == "indeterminate":
                bar.stop()
            n, total, unit = saved or (0, 0, "")
            bar.configure(mode="determinate", maximum=max(1, total),
                          value=n if total else int(complete))
            label = f"{n}/{total} {unit}" if saved else ("Complete" if complete else "—")
        self.count_labels[i].configure(text=label)

    def refresh(self):
        done = self.state.get("done",[])
        demo = self.mode.get()=="Demo"
        workbook = self.workbook_path()
        self.open_excel.configure(state="normal" if workbook and workbook.is_file() else "disabled")
        ready = bool(self.project) and not self.busy
        for i in range(6):
            self.show_count(i)
            self.lights[i].configure(text="▶ Running" if self.active_step == i else "◩ Partial" if i==0 and self.state.get("accepted_partial") else ("■ Complete" if i in done else "◩ Partial" if i in (3, 4) and self.state.get("counts", {}).get(str(i), (0,))[0] else "□ Pending"),
                                     foreground="#976300" if i==0 and self.state.get("accepted_partial") else ("#188447" if i in done else "#777777"))
            enabled = ready and demo and (i==0 or (min(i-1,2) in done))
            self.buttons[i].configure(state="normal" if enabled else "disabled")
        self.run.configure(state="normal" if ready and not demo else "disabled")
        self.importer.configure(state="normal" if ready else "disabled")
        self.select.configure(state="disabled" if self.busy else "normal")
        self.format_box.configure(state="disabled" if self.busy else "readonly")
        for button in self.pickers:
            button.configure(state="disabled" if self.busy else "normal")
        for entry in self.entries:
            entry.configure(state="disabled" if self.busy else "normal")

    def start(self, step):
        settings = {k:v.get().strip() for k,v in self.settings.items()}
        local = list(self.files) if not settings["url"] else []
        if step in (None,0) and not (local or settings["url"]):
            messagebox.showinfo("Source required","Paste a YouTube link or choose local audio files.")
            return
        try:
            if int(settings["pause"]) < 1:
                raise ValueError
        except ValueError:
            messagebox.showerror("Minimum silence","Enter a positive whole number of milliseconds.")
            return
        from local_asr import inspect_model
        for stage, key in ((4, "language_model"), (3, "phone_model")):
            if step == stage or (step is None and settings[key]):
                try:
                    inspect_model(settings[key], phonemic=stage == 3)
                except ValueError as exc:
                    messagebox.showerror("Choose a " + key.replace("_", " "), str(exc))
                    return
        old = self.state.get("settings",{})
        if step not in (0,None) and old and (old.get("url")!=settings["url"]):
            messagebox.showinfo("Source changed","Run the download step to start a new corpus.")
            return
        if step in (None,0) and (settings["url"]!=old.get("url") or local!=self.state.get("files",[]) or not self.state):
            self.state = {"corpus":"Corpus-"+uuid4().hex[:8],"done":[]}
        if old and settings["pause"]!=old.get("pause") and 2 in self.state["done"]:
            if step not in (None,0,1,2):
                messagebox.showinfo("Silence duration changed","Build the corpus with this setting first.")
                return
            self.state["corpus"]="Corpus-"+uuid4().hex[:8]
            self.state["done"]=[i for i in self.state["done"] if i<2]
            for i in range(2, 6):
                self.state.get("counts", {}).pop(str(i), None)
        if step in (None,0):
            self.state["files"]=local
        self.state["settings"]=settings
        _write_json(self.project/"corpus-session.json",self.state)
        self.busy=True
        self.stop.clear()
        self.refresh()
        threading.Thread(target=self.work,args=(step,settings),daemon=True).start()

    def progress(self, message):
        if self.stop.is_set():
            raise Stopped("Stopped at a checkpoint")
        self.events.put(("status",message))

    def work(self, step, s):
        state=self.state
        corpus=self.project/state["corpus"]
        pass_errors = []
        try:
            for i in ORDER if step is None else (step,):
                if step is None and ((i == 3 and not s["phone_model"]) or (i == 4 and not s["language_model"])):
                    continue
                # Annotation passes recheck pending rows, including rows edited since the last run.
                if step is None and i in state["done"] and i < 3:
                    continue
                if i == 5 and pass_errors:
                    break
                self.progress(STEPS[i])
                counts = state.setdefault("counts", {})
                counts.pop(str(i), None)
                if i in state["done"]:
                    state["done"].remove(i)
                self.events.put(("begin", i))

                def on_count(n, total, unit):
                    counts[str(i)] = (n, total, unit)
                    self.events.put(("count", i))

                errors=[]
                if i==0:
                    if state["files"]:
                        state["sources"]=import_audio(state["files"],self.project,self.progress,on_count=on_count)
                    else:
                        state["sources"],errors=YtDownloader().download(s["url"],self.project,self.progress,on_count=on_count)
                elif i==1:
                    state["vocals"]=VoiceIsolator().isolate(state["sources"],self.project,self.progress,on_count=on_count)
                elif i==2:
                    result=CorpusBuilder().build(state["vocals"],corpus,int(s["pause"]),self.progress,on_count=on_count)
                    self.events.put(("detail",f'{sum(r["segments"] for r in result["recordings"])} segments'))
                elif i in (3,4):
                    role = "phone" if i == 3 else "language"
                    try:
                        errors = transcribe(corpus, role, s[role + "_model"], s["language"], s["phone_format"],
                                            progress=self.progress, on_count=on_count)
                    except Stopped:
                        raise
                    except Exception as exc:
                        errors = [str(exc)]
                    finally:
                        sync_annotation_progress(corpus, state)
                    if not errors and i not in state["done"]:
                        errors = ["No completed segments found for this transcription pass."]
                    if errors and step is None:
                        pass_errors.extend(f"{role}: {error}" for error in errors)
                        continue
                else:
                    export_workbook(corpus, self.progress, on_count=on_count)
                if errors:
                    if i==0 and state.get("sources"):
                        state["partial_sources"]=True
                    raise RuntimeError("\n".join(errors))
                if i in (3,4) and 5 in state["done"]:
                    state["done"].remove(5)
                    counts.pop("5", None)
                if i==0:
                    state.pop("accepted_partial",None)
                if i not in state["done"]:
                    state["done"].append(i)
                _write_json(self.project/"corpus-session.json",state)
                self.events.put(("complete",i))
                if step is not None and i in (0,1):
                    self.events.put(("reveal",self.project/("originals" if i==0 else "vocals")))
            if pass_errors:
                raise RuntimeError("\n".join(pass_errors))
            note = "Finished"
            if (corpus/"manifest.json").exists():
                recs = read_json(corpus/"manifest.json",{})["recordings"]
                note += f" · {len(recs)} recordings · {sum(r['segments'] for r in recs)} segments"
            self.events.put(("status",note))
        except Stopped as exc:
            self.events.put(("status",str(exc)))
        except Exception as exc:
            traceback.print_exc()
            self.events.put(("error",str(exc)))
        finally:
            try:
                _write_json(self.project/"corpus-session.json",state)
            finally:
                self.events.put(("idle",None))

    def poll(self):
        while not self.events.empty():
            kind,data=self.events.get()
            if kind=="idle":
                self.busy=False
                self.active_step=None
                self.refresh()
            elif kind=="begin":
                self.started_at=time.monotonic()
                self.active_step=data
                self.refresh()
            elif kind=="count":
                self.show_count(data)
            elif kind=="complete":
                self.active_step=None
                self.refresh()
            elif kind=="reveal":
                reveal(data)
            elif kind=="preview":
                self.message.set("Preview complete")
                messagebox.showinfo(data[0],data[1] or "Empty output")
            elif kind=="error":
                print(data, file=sys.stderr, flush=True)
                self.message.set(data[:280])
                messagebox.showerror("Stage incomplete",data[:1500])
                if self.state.pop("partial_sources",False) and messagebox.askyesno("Partial playlist","Continue with the recordings that downloaded?"):
                    self.state["accepted_partial"]=True
                    if 0 not in self.state["done"]:
                        self.state["done"].append(0)
                    _write_json(self.project/"corpus-session.json",self.state)
            else:
                self.message.set(data)
        if self.active_step is not None:
            self.show_count(self.active_step)
        self.root.after(120,self.poll)

    def close(self):
        if self.busy:
            self.stop.set()
            self.message.set("Stopping at the next checkpoint. Close again once idle.")
        else:
            self.root.destroy()


def main():
    window=Tk()
    Desktop(window)
    window.mainloop()


if __name__ == "__main__":
    main()
