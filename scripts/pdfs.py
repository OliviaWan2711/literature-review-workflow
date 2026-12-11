"""Bounded Poppler validation and unambiguous matching of work and PDF."""
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess

from common import Problem
from records import DOI_PATTERN, doi, edition_numbers, family, isbn_values, norm, primary_doi

CHAPTER_COVER = re.compile(r"(?im)^\s*(?:chapter title|book title):")
PREVIEW = re.compile(r"(?im)^\s*(?:abstract only|preview only|cover page only|sample chapter)\s*$")


def book_compatible(front, record, *, allow_ambiguous=False):
    expected = record.get("edition")
    target_editions = edition_numbers(f"{expected or ''} edition")
    found_editions = edition_numbers(front)
    # A single printed edition statement is meaningful. A passage that mentions
    # several editions calls for visual review when there is no shared ISBN.
    supplied = isbn_values(record.get("ISBN"))
    lines = re.findall(r"(?im)\bisbn(?:[- ]?1[03])?\s*:?\s*([0-9Xx][0-9Xx-]{9,16})(?![0-9Xx-])", front)
    observed = isbn_values(" ".join(lines))
    if supplied and observed and not supplied & observed:
        return False
    return not (target_editions and found_editions and
                (target_editions.isdisjoint(found_editions) or
                 (not allow_ambiguous and len(found_editions) > 1 and not supplied & observed)))


def conflicts_with_work(info, record):
    """Surface positive contradictions while allowing visually checked scans."""
    front = info["front"][:4500]
    wanted_doi = primary_doi(record)
    stated_dois = re.findall(r"(?im)^\s*(?:doi\s*:\s*|https?://(?:dx\.)?doi\.org/)(10\.\S+)", front)
    subject_doi = re.fullmatch(r"(?i)(?:doi\s*:\s*|https?://(?:dx\.)?doi\.org/)?(10\.\S+)",
                               info["subject"].strip())
    if subject_doi:
        stated_dois.append(subject_doi.group(1))
    observed_dois = {d for value in stated_dois if (d := doi(value))}
    if wanted_doi and observed_dois and wanted_doi not in observed_dois:
        return True
    expected, supplied = norm(record.get("title")), norm(info["title"])
    if (not expected or not supplied or expected in norm(front) or
            expected in supplied or supplied in expected or
            supplied.startswith(("microsoft word ", "microsoft powerpoint ", "untitled document "))):
        return False
    text_words, title_words = set(supplied.split()), set(expected.split())
    if len(text_words) < 3 or len(supplied) < 18:
        return False
    return len(text_words & title_words) / min(len(text_words), len(title_words)) < .4


def poppler(tool):
    found = shutil.which(tool)
    if found:
        return found
    bundled = (Path.home() / ".cache/codex-runtimes/codex-primary-runtime/dependencies"
               / "native/poppler/poppler/bin" / tool)
    if bundled.is_file():
        return str(bundled)
    raise Problem("Install Poppler (pdfinfo and pdftotext) or add it to PATH")


def parse(tool, args):
    try:
        output = subprocess.run([poppler(tool), *args], capture_output=True, timeout=20, check=False,
                                encoding="utf-8", errors="replace", env={**os.environ, "LC_ALL": "C"})
    except (subprocess.TimeoutExpired, OSError):
        raise Problem(f"{tool} could not read the PDF") from None
    if output.returncode or "Syntax Error:" in output.stderr:
        raise Problem(f"{tool} detected an unreadable or malformed PDF")
    return output.stdout


def inspect(path, limit, *, strong=True):
    path = path.absolute()
    if not path.is_file() or path.is_symlink() or path.stat().st_size > limit:
        raise Problem("PDF is missing, a link, or exceeds size limit")
    with path.open("rb") as stream:
        if not stream.read(8).startswith(b"%PDF-"):
            raise Problem("File does not have a PDF header")
        stream.seek(max(0, path.stat().st_size - 8192))
        if b"%%EOF" not in stream.read():
            raise Problem("PDF is missing its end marker")
    meta = parse("pdfinfo", [str(path)])
    fields = dict(re.findall(r"^([A-Za-z][\w ]*):\s*(.*?)\s*$", meta, re.M))
    pages = int(fields.get("Pages", "0"))
    if not pages or fields.get("Encrypted", "").lower().startswith("yes"):
        raise Problem("PDF is encrypted or empty")
    if not strong:
        return {"pages": pages}
    front = parse("pdftotext", ["-f", "1", "-l", str(min(pages, 2)), str(path), "-"])[:18000]
    last = parse("pdftotext", ["-f", str(pages), "-l", str(pages), str(path), "-"])[:10000] if pages > 2 else front
    tokens = len(norm(front).split()) + (len(norm(last).split()) if pages > 2 else 0)
    info = {"pages": pages, "front": front, "author": fields.get("Author", ""),
            "title": fields.get("Title", ""), "subject": fields.get("Subject", ""),
            "needs_review": tokens < 160 or pages == 1}
    if PREVIEW.search(front):
        info["needs_review"] = True
    return info


def match(info, record):
    if info["needs_review"]:
        return False
    # References often contain other DOIs. Use metadata or the opening block.
    front = info["front"][:4500]
    target = primary_doi(record)
    observed = {doi(v) for v in DOI_PATTERN.findall(info["subject"] + " " + front[:1800])}
    t = norm(record.get("title"))
    text = norm(front)
    meta_title = norm(info["title"])
    names = [family(x) for x in record.get("creators", []) if family(x)]
    text_authors = " ".join([text, norm(info["author"])])
    name_match = any(re.search(r"(?<!\w)" + re.escape(n) + r"(?!\w)", text_authors) for n in names)
    exact_title = bool(t and (meta_title == t or (len(t) > 15 and t in text)))
    # Cover vs entire volume. Compare both article page ranges when reliable.
    if record.get("itemType") == "book":
        expected_pages = re.fullmatch(r"\s*(\d+)\s*", str(record.get("numPages", "")))
        if (info["pages"] < 20 or CHAPTER_COVER.search(front) or not book_compatible(front, record) or
                expected_pages and int(expected_pages.group(1)) > info["pages"]):
            return False
    span = re.fullmatch(r"(\d+)\s*[-–]\s*(\d+)", record.get("pages", ""))
    if span:
        count = int(span[2]) - int(span[1]) + 1
        if 3 < count < 100 and info["pages"] < count * .60:
            return False
    if " front matter " in " " + meta_title + " " or " table of contents " in " " + meta_title + " ":
        return False
    if target and target in observed and exact_title:
        return True
    if target and observed and target not in observed:
        return False
    return exact_title and name_match


def identify(info, rows):
    candidates = [key for key, row in rows.items() if match(info, row)]
    return candidates[0] if len(candidates) == 1 else None


def md5_file(path):
    result = hashlib.md5(usedforsecurity=False)
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024**2), b""):
            result.update(block)
    return result.hexdigest()
