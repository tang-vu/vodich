"""Source-addressed excerpts from drawings, workbooks, and project records."""

import csv
import xml.etree.ElementTree as ET
from contextlib import closing
from io import BytesIO, StringIO
from pathlib import PurePosixPath
from zipfile import ZipFile

import pypdfium2 as pdfium
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter, range_boundaries


def excerpts(lines, start, query, limit=50):
    result = []
    sample = []
    for number, value in enumerate(lines, 1):
        if len(sample) < 5 and value.strip():
            sample.append(f"{number}: {value[:400]}")
        if number < start or (query and query.casefold() not in value.casefold()):
            continue
        result.append(f"{number}: {value[:1400]}")
        if len(result) >= limit:
            break
    if result:
        return "\n".join(result)
    return (
        "No literal match in the selected range. Omit query to read consecutive rows. "
        "Beginning of source:\n" + "\n".join(sample)
    )


def pdf_text(data, page, query):
    with closing(pdfium.PdfDocument(data)) as document:
        if page > len(document):
            raise ValueError(f"PDF has {len(document)} pages")
        output = [f"{len(document)} PDF pages"]
        pages = range(page - 1, min(len(document), page + (35 if query else 0)))
        for index in pages:
            with (
                closing(document[index]) as sheet,
                closing(sheet.get_textpage()) as text,
            ):
                body = text.get_text_bounded().replace("\r\n", "\n").strip()
            if not query or query.casefold() in body.casefold():
                if query:
                    where = body.casefold().find(query.casefold())
                    body = body[max(0, where - 250) : where + 700]
                output.append(
                    f"Page {index + 1}\n{body[:14000] or 'No text layer; use view.'}"
                )
        if len(output) == 1:
            output.append(
                f"No text match on pages {page}–{pages.stop}. Use view for scanned sheets."
            )
        return "\n".join(output)


def workbook_text(data, sheet_name, cells, query, start):
    # Keep formulas visible. Cached values may be stale in producer applications.
    with closing(load_workbook(BytesIO(data), read_only=True, data_only=False)) as book:
        if not sheet_name:
            return "\n".join(
                f"{s.title}: rows={s.max_row}, columns={s.max_column}"
                for s in book.worksheets
            )
        sheet = book[sheet_name]
        if cells:
            c0, r0, c1, r1 = range_boundaries(cells)
            if None in (c0, r0, c1, r1) or c1 < c0 or r1 < r0:
                raise ValueError("use a bounded range such as B2:M40")
            if (c1 - c0 + 1) * (r1 - r0 + 1) > 30000:
                raise ValueError("select at most 30000 cells per call")
        else:
            r0, c0 = start, 1
            r1, c1 = start + (1200 if query else 39), min(sheet.max_column or 40, 72)
        lines = []
        for r, row in enumerate(
            sheet.iter_rows(
                min_row=r0, max_row=r1, min_col=c0, max_col=c1, values_only=True
            ),
            r0,
        ):
            text = " | ".join(
                f"{get_column_letter(c)}{r}={str(v)[:400]}"
                for c, v in enumerate(row, c0)
                if v is not None
            )
            if text and (not query or query.casefold() in text.casefold()):
                lines.append(text)
            if len(lines) >= 100:
                break
        return f"Sheet {sheet.title}, rows {r0}–{r1}\n" + (
            "\n".join(lines) or "No matching values."
        )


def extract(data, path, args):
    suffix = PurePosixPath(path).suffix.lower()
    query = args.get("query", "")
    start = max(1, int(args.get("start", 1)))
    if suffix == ".pdf" or b"%PDF-" in data[:1024]:
        return pdf_text(data, start, query)
    if suffix in {".xlsx", ".xlsm"}:
        return workbook_text(data, args.get("sheet"), args.get("cells"), query, start)
    if suffix == ".docx":
        tags = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
        with ZipFile(BytesIO(data)) as archive:
            if archive.getinfo("word/document.xml").file_size > 30_000_000:
                raise ValueError("extract a narrower part in the task container")
            root = ET.fromstring(archive.read("word/document.xml"))
        paragraphs = (
            "".join(node.text or "" for node in p.findall(".//w:t", tags))
            for p in root.findall(".//w:p", tags)
        )
        return excerpts(paragraphs, start, query)
    if b"\x00" in data[:300]:
        raise ValueError(
            "binary format; inspect with the project's task-side tools or use view"
        )
    text = data.decode("utf-8-sig", errors="replace")
    if suffix in {".csv", ".tsv"}:
        rows = csv.reader(StringIO(text), delimiter="," if suffix == ".csv" else "\t")
        header = next(rows, [])

        def records():
            yield " | ".join(header)
            for row in rows:
                yield " | ".join(
                    f"{header[i] if i < len(header) else f'column {i + 1}'}={v}"
                    for i, v in enumerate(row)
                )

        return excerpts(records(), start, query)
    return excerpts(text.splitlines(), start, query)
