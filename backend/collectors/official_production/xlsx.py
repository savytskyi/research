"""Read cached cells from a named official XLSX worksheet without dataframe dependencies."""

import io
import posixpath
import re
import xml.etree.ElementTree as ET
import zipfile

MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"


def worksheet_rows(content, name):
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        workbook = ET.fromstring(archive.read("xl/workbook.xml"))
        sheet = next(
            (s for s in workbook.iter(MAIN + "sheet") if s.attrib.get("name") == name),
            None,
        )
        if sheet is None:
            raise ValueError(f"Missing XLSX worksheet {name}")
        relationships = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
        relationship = next(
            (
                r
                for r in relationships
                if r.attrib.get("Id") == sheet.attrib[REL + "id"]
            ),
            None,
        )
        if relationship is None or relationship.attrib.get("TargetMode") == "External":
            raise ValueError("Invalid worksheet relationship")
        target = relationship.attrib["Target"]
        path = posixpath.normpath(
            target.lstrip("/")
            if target.startswith("/")
            else posixpath.join("xl", target)
        )
        if not path.startswith("xl/"):
            raise ValueError("Invalid worksheet path")
        strings = []
        if "xl/sharedStrings.xml" in archive.namelist():
            shared = ET.fromstring(archive.read("xl/sharedStrings.xml"))
            strings = [
                "".join(t.text or "" for t in item.iter(MAIN + "t")) for item in shared
            ]
        root = ET.fromstring(archive.read(path))
        result = []
        for row in root.iter(MAIN + "row"):
            index = int(row.attrib["r"]) - 1
            if not 0 <= index < 1048576:
                raise ValueError("Invalid Excel row")
            if index < 6:
                while len(result) <= index:
                    result.append([])
                cells = result[index]
            else:
                cells = []
                result.append(cells)
            for cell in row.findall(MAIN + "c"):
                letters = re.match(r"[A-Z]+", cell.attrib["r"]).group()
                column = 0
                for letter in letters:
                    column = column * 26 + ord(letter) - 64
                if column > 1000:
                    raise ValueError("Unexpectedly wide official worksheet")
                while len(cells) < column:
                    cells.append(None)
                raw = cell.findtext(MAIN + "v")
                kind = cell.attrib.get("t")
                if kind == "s":
                    value = strings[int(raw)] if raw is not None else None
                elif kind == "inlineStr":
                    value = "".join(t.text or "" for t in cell.iter(MAIN + "t"))
                elif kind in ("str", "e"):
                    value = raw
                else:
                    value = float(raw) if raw is not None else None
                cells[column - 1] = value
        return result
