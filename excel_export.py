"""Export a portable index of the corpus and its local WAV clips."""
import csv
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote

from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from pipeline import counted, read_json


def export_workbook(corpus, progress=print, on_count=None):
    recordings = read_json(corpus / "manifest.json", {}).get("recordings", [])
    if not recordings:
        raise ValueError("Build a corpus with at least one recording before exporting.")
    book = Workbook()
    book.remove(book.active)
    names = {"history"}  # Reserved by Excel.
    for recording in counted(recordings, len(recordings), "recordings", on_count):
        title = recording["title"]
        progress("Exporting " + title)
        base = re.sub(r"[\\/*?:\[\]\x00-\x1f]", "-", title).strip(" '") or "Recording"
        name = base[:31].rstrip("'")
        n = 2
        while name.casefold() in names:
            suffix = f" ({n})"
            name = base[:31-len(suffix)] + suffix
            n += 1
        names.add(name.casefold())
        sheet = book.create_sheet(name)
        table = corpus / recording["csv"]
        with table.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            headers = reader.fieldnames
            if not headers:
                raise ValueError(f"Missing header in {table}")
            sheet.append(headers)
            for index, field in enumerate(headers, 1):
                sheet.cell(1, index).font = Font(bold=True)
                width = 48 if "transcription" in field or "path" in field else 24
                sheet.column_dimensions[get_column_letter(index)].width = width
            for row_number, row in enumerate(reader, 2):
                for index, field in enumerate(headers, 1):
                    value = row[field]
                    cell = sheet.cell(row_number, index)
                    if field in ("start_seconds", "end_seconds") and value:
                        cell.value = float(value)
                    else:
                        cell.value = value
                        cell.data_type = "s"  # Preserve literal transcript text, even leading '='.
                    if field == "audio_slice_path" and value:
                        clip = (table.parent / value).resolve()
                        if not clip.is_file():
                            raise FileNotFoundError(f"Missing clip: {clip}")
                        cell.hyperlink = quote(clip.relative_to(corpus.resolve()).as_posix(), safe="/")
                        cell.style = "Hyperlink"
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
    destination = corpus / "Corpus.xlsx"
    with TemporaryDirectory(dir=corpus) as tmp:
        staged = Path(tmp) / destination.name
        book.save(staged)
        staged.replace(destination)
    return destination
