"""Read-only structural checks executed in the task container via the PLE protocol."""

import ast
import json
import os
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path


def inspect_file(name):
    path = Path(name)
    if path.is_symlink():
        return "symlink; materialize the deliverable as a regular file"
    if path.is_dir():
        files = [p for p in path.rglob("*") if p.is_file() and not p.is_symlink()]
        if not files:
            return "empty directory"
        for child in files:
            reason = inspect_file(str(child))
            if reason:
                return f"{child.relative_to(path)}: {reason}"
        return None
    if not path.is_file() or not path.stat().st_size:
        return "missing or empty"
    suffix = path.suffix.lower()
    if suffix in {".xlsx", ".docx", ".pptx", ".xlsm"}:
        main = {".docx": "word/document.xml", ".pptx": "ppt/presentation.xml"}.get(
            suffix, "xl/workbook.xml"
        )
        with zipfile.ZipFile(path) as archive:
            for item in ("[Content_Types].xml", main):
                ET.fromstring(archive.read(item))
            if archive.testzip():
                return "damaged Office archive"
    elif suffix == ".json":
        json.loads(path.read_bytes())
    elif suffix == ".py":
        ast.parse(path.read_bytes(), filename=name)
    elif suffix == ".pdf":
        with path.open("rb") as stream:
            if b"%PDF-" not in stream.read(1024):
                return "missing PDF header"
            stream.seek(max(0, path.stat().st_size - 4096), os.SEEK_SET)
            if b"%%EOF" not in stream.read():
                return "missing PDF trailer"
    elif suffix == ".ifc":
        with path.open("rb") as stream:
            if not re.search(rb"(?<![\w-])ISO-10303-21;", stream.read(2048), re.I):
                return "missing IFC exchange header"
            marker = b"END-ISO-10303-21;"
            stream.seek(max(0, path.stat().st_size - 65536))
            if marker not in stream.read().upper():
                # A signed exchange or trailing comments can extend past the tail window.
                stream.seek(0)
                overlap = b""
                for part in iter(lambda: stream.read(65536), b""):
                    block = overlap + part.upper()
                    if marker in block:
                        break
                    overlap = block[-(len(marker) - 1):]
                else:
                    return "missing IFC exchange terminator"
    return None


def check(paths):
    results = []
    for path in paths:
        try:
            issue = inspect_file(path)
        except (
            OSError,
            ValueError,
            KeyError,
            RuntimeError,
            SyntaxError,
            zipfile.BadZipFile,
            ET.ParseError,
        ) as exc:
            issue = str(exc)[:400]
        row = {"path": path, "issue": issue}
        source = Path(path)
        if (
            not issue
            and len(results) < 4
            and source.suffix.lower() in {".json", ".csv", ".tsv", ".md", ".txt"}
            and source.is_file()
        ):
            with source.open("rb") as handle:
                row["preview"] = handle.read(1800).decode("utf-8", errors="replace")
        results.append(row)
    return results


if __name__ == "__main__":
    print(json.dumps(check(sys.argv[1:])))
