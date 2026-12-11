"""Normalize provider metadata and match bibliographic editions conservatively."""
from collections import defaultdict
import html
import re
import unicodedata
from urllib.parse import quote, unquote, urlsplit

from common import public_link

DOI_PATTERN = re.compile(r"10\.\d{4,9}/[\w.()/:;+\-]+", re.I)
TYPES = {
    "article": "journalArticle", "journal-article": "journalArticle", "book": "book",
    "monograph": "book", "edited-book": "book", "book-chapter": "bookSection",
    "book-section": "bookSection", "book-part": "bookSection",
    "proceedings-article": "conferencePaper", "proceedings": "conferencePaper", "conference-paper": "conferencePaper",
    "report": "report", "preprint": "preprint", "posted-content": "preprint",
    "review": "journalArticle", "dissertation": "thesis", "dataset": "dataset"
}
VERSION = {"publishedVersion": "published", "acceptedVersion": "accepted",
           "submittedVersion": "preprint", "published": "published", "accepted": "accepted",
           "preprint": "preprint"}
EDITIONS = ("first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth", "tenth")
EDITION = re.compile(r"\b(\d+(?:st|nd|rd|th)?|" + "|".join(EDITIONS) + r")\s+(?:edition|ed\b)")


def doi(value):
    match = DOI_PATTERN.search(unquote(str(value or "")))
    return match.group().rstrip(".,;").lower() if match else ""


def plain(value):
    return " ".join(html.unescape(re.sub(r"<[^>]*>", " ", str(value or ""))).split())


def norm(value):
    v = unicodedata.normalize("NFKD", plain(value).casefold())
    return " ".join(re.findall(r"[^\W_]+", "".join(c for c in v if not unicodedata.combining(c))))


def edition_numbers(text):
    found = set()
    for match in EDITION.finditer(norm(text)):
        value = match.group(1)
        number = re.match(r"\d+", value)
        found.add(int(number.group()) if number else EDITIONS.index(value) + 1)
    return found


def family(author):
    return norm(author.get("lastName") or author.get("name", "").split(" ")[-1])


def creator(name="", first="", last="", role="author"):
    if last:
        return {"firstName": first or "", "lastName": last, "creatorType": role}
    parts = (name or "").split()
    if not parts:
        return None
    if len(parts) == 1:
        return {"name": parts[0], "creatorType": role}
    return {"firstName": " ".join(parts[:-1]), "lastName": parts[-1], "creatorType": role}


def isbn_values(value):
    values = set()
    for raw in re.split(r"[;,\s]+", (value or "").strip()):
        raw = re.sub(r"[^\dXx]", "", raw).upper()
        if re.fullmatch(r"\d{9}[\dX]", raw):
            total = sum((10 - i) * (10 if c == "X" else int(c)) for i, c in enumerate(raw))
            if total % 11:
                continue
            prefix = "978" + raw[:9]
            raw = prefix + str((-sum(int(c) * (1, 3)[i % 2] for i, c in enumerate(prefix))) % 10)
        if re.fullmatch(r"97[89]\d{10}", raw) and sum(int(c) * (1, 3)[i % 2] for i, c in enumerate(raw)) % 10 == 0:
            values.add(raw)
    return values


def stable(value):
    u = public_link(value)
    p = urlsplit(u)
    if p.hostname in ("www.jstor.org", "jstor.org") and re.fullmatch(r"/stable/[A-Za-z0-9_.:/-]+", p.path):
        if not p.path.startswith("/stable/pdf/"):
            return "https://www.jstor.org" + p.path.rstrip("/")
    return ""


def year(record):
    match = re.search(r"(?<!\d)(?:1[4-9]\d{2}|20\d{2})(?!\d)", str(record.get("date", "")))
    return int(match.group()) if match else None


def primary_doi(record):
    return doi(record.get("DOI")) or extra_ids(record).get("DOI", "")


def extra_ids(record):
    extra = record.get("extra") or ""
    matches = dict(re.findall(r"(?im)^(DOI|OpenAlex|Semantic Scholar):\s*([^\r\n]+)", extra))
    result = dict(record.get("ids") or {})
    for key, val in matches.items():
        result.setdefault(key, val.strip())
    if "DOI" in result:
        result["DOI"] = doi(result["DOI"])
    return result


def classify(a, b):
    """Return same, ambiguous, or separate. Keep editions and preprints distinct."""
    ai, bi = extra_ids(a), extra_ids(b)
    ta, tb = a.get("itemType"), b.get("itemType")
    da, db = primary_doi(a), primary_doi(b)
    an, bn = norm(a.get("title")), norm(b.get("title"))
    sa, sb = isbn_values(a.get("ISBN")), isbn_values(b.get("ISBN"))
    fa = [family(x) for x in a.get("creators", [])]
    fb = [family(x) for x in b.get("creators", [])]
    near = an and bn and len(an) >= 15 and len(bn) >= 15 and an == bn
    if "preprint" in (ta, tb) and ta != tb:
        return "separate"
    if {ta, tb} == {"book", "bookSection"}:
        return "separate"
    if ta == tb == "book":
        a_edition = edition_numbers(f"{a.get('edition') or ''} edition")
        b_edition = edition_numbers(f"{b.get('edition') or ''} edition")
        if a_edition and b_edition and a_edition.isdisjoint(b_edition):
            return "separate"
    if da and db and da != db:
        return "ambiguous" if near and (not fa or not fb or fa[0] == fb[0]) else "separate"
    if sa and sb and not sa & sb and ta == tb == "book":
        return "separate"
    strong = bool(da and da == db) or any(ai.get(k) and ai[k] == bi.get(k) for k in ("OpenAlex", "Semantic Scholar"))
    if strong:
        tokens_a, tokens_b = set(an.split()), set(bn.split())
        if an and bn and len(tokens_a & tokens_b) / max(1, min(len(tokens_a), len(tokens_b))) < .5:
            return "ambiguous"
        return "same"
    if ta == tb == "book" and sa & sb and near:
        return "same"
    if not near:
        return "separate"
    ya, yb = year(a), year(b)
    if fa and fb and fa[0] != fb[0]:
        return "separate"
    if ta == tb == "book":
        return "same" if fa and fb and ya and ya == yb and not (sa or sb) else "ambiguous"
    if fa and fb and ya and yb and abs(ya - yb) <= 1:
        return "same"
    return "ambiguous"


def identity_keys(record):
    keys = []
    if primary_doi(record):
        keys.append(("doi", primary_doi(record)))
    for k, v in extra_ids(record).items():
        if k != "DOI" and v:
            keys.append((k, v))
    keys += [("isbn", n) for n in isbn_values(record.get("ISBN"))]
    if title := norm(record.get("title")):
        keys.append(("title", title))
    return keys


class Index:
    def __init__(self, records=()):
        self.by_identity = defaultdict(dict)
        for key, record in records:
            self.add(key, record)

    def add(self, key, record):
        for identity in identity_keys(record):
            self.by_identity[identity][key] = record

    def match(self, record):
        matches = {}
        for identity in identity_keys(record):
            matches.update(self.by_identity[identity])
        same, uncertain = [], []
        for key, other in matches.items():
            kind = classify(record, other)
            if kind == "same":
                same.append(key)
            elif kind == "ambiguous":
                uncertain.append(key)
        return same, uncertain


def abstract_oa(raw):
    positions = {}
    for word, offsets in (raw or {}).items():
        for idx in offsets:
            positions[idx] = word
    return " ".join(positions[i] for i in sorted(positions))


def location(url="", landing="", version="", source="", oa=True):
    result = {
        "pdf": public_link(url), "landing": public_link(landing), "version": VERSION.get(version, "unknown"),
        "source": source, "oa": bool(oa)
    }
    return result if result["pdf"] or result["landing"] else None


def compact(data):
    return {k: v for k, v in data.items() if v not in (None, "", [], {})}


def from_openalex(w):
    source = ((w.get("primary_location") or {}).get("source") or {})
    bib = w.get("biblio") or {}
    pages = [bib.get("first_page"), bib.get("last_page")]
    authors = [creator(a.get("author", {}).get("display_name", "")) for a in w.get("authorships", [])]
    d = doi(w.get("doi"))
    ident = (w.get("id") or "").split("/")[-1]
    locs = [location(l.get("pdf_url"), l.get("landing_page_url"), l.get("version"),
                     "OpenAlex", l.get("is_oa", False)) for l in w.get("locations", [])]
    return compact({
        "title": w.get("display_name") or w.get("title"), "DOI": d,
        "itemType": TYPES.get(w.get("type"), "document"), "date": w.get("publication_date") or str(w.get("publication_year") or ""),
        "creators": [x for x in authors if x], "abstractNote": abstract_oa(w.get("abstract_inverted_index")),
        "venue": source.get("display_name"), "language": w.get("language"),
        "volume": bib.get("volume"), "issue": bib.get("issue"),
        "pages": "-".join(dict.fromkeys(x for x in pages if x)), "ids": {"OpenAlex": ident} if ident else {},
        "url": public_link((w.get("primary_location") or {}).get("landing_page_url")),
        "citations": w.get("cited_by_count"), "fwci": w.get("fwci"),
        "percentile": (w.get("citation_normalized_percentile") or {}).get("value"),
        "references": [x.split("/")[-1] for x in w.get("referenced_works", [])],
        "related": [x.split("/")[-1] for x in w.get("related_works", [])],
        "oa_locations": [x for x in locs if x],
        "cached_pdf": bool((w.get("content_urls") or {}).get("pdf")) and bool((w.get("open_access") or {}).get("is_oa")),
        "retracted": w.get("is_retracted", False)
    })


def from_crossref(w):
    paper_title = plain((w.get("title") or [""])[0])
    subtitle = plain((w.get("subtitle") or [""])[0])
    if subtitle and norm(subtitle) not in norm(paper_title):
        paper_title += ": " + subtitle
    date = next(((w.get(key) or {}).get("date-parts", [[]])[0]
                 for key in ("published", "issued", "published-print", "published-online")
                 if (w.get(key) or {}).get("date-parts", [[]])[0]), [])
    authors = [creator(a.get("name"), a.get("given"), a.get("family"), label)
               for label in ("author", "editor") for a in w.get(label, [])]
    return compact({
        "title": paper_title, "DOI": doi(w.get("DOI")),
        "itemType": TYPES.get(w.get("type"), "document"),
        "date": "-".join([str(date[0])] + [f"{x:02d}" for x in date[1:]]) if date else "",
        "creators": [x for x in authors if x], "abstractNote": plain(w.get("abstract")),
        "venue": (w.get("container-title") or [""])[0], "publisher": w.get("publisher"),
        "volume": w.get("volume"), "issue": w.get("issue"), "pages": w.get("page"),
        "ISBN": " ".join(w.get("ISBN") or []), "language": w.get("language"),
        "url": public_link(w.get("URL")), "citations": w.get("is-referenced-by-count"),
        "relations": w.get("relation"), "edition": w.get("edition-number")
    })


def from_s2(w):
    types = w.get("publicationTypes") or []
    venue = (w.get("journal") or {}).get("name") or w.get("venue")
    kind = next((value for name, value in (
        ("Review", "journalArticle"), ("JournalArticle", "journalArticle"), ("Book", "book"),
        ("BookSection", "bookSection"), ("Conference", "conferencePaper")
    ) if name in types), "document")
    oa = w.get("openAccessPdf") or {}
    loc = location(oa.get("url"), version="", source="Semantic Scholar")
    return compact({
        "title": w.get("title"), "DOI": doi((w.get("externalIds") or {}).get("DOI")),
        "itemType": kind, "date": w.get("publicationDate") or str(w.get("year") or ""),
        "creators": [a for x in (w.get("authors") or []) if (a := creator(x.get("name")))],
        "abstractNote": w.get("abstract"), "venue": venue, "citations": w.get("citationCount"),
        "ids": {"Semantic Scholar": w["paperId"]} if w.get("paperId") else {},
        "url": public_link(w.get("url")), "oa_locations": [loc] if loc else []
    })


def merge(record, new):
    for key, value in new.items():
        if key in ("oa_locations", "references", "related"):
            arr = record.setdefault(key, [])
            arr.extend(v for v in value if v not in arr)
        elif key == "ids":
            record.setdefault(key, {}).update({k: v for k, v in value.items() if k not in record.get(key, {})})
        elif key in ("cached_pdf", "retracted"):
            record[key] = bool(record.get(key) or value)
        elif value and (not record.get(key) or (key == "itemType" and record[key] == "document")):
            record[key] = value


def landing(record):
    links = [record.get("jstor"), record.get("url")] + [x.get("landing") for x in record.get("oa_locations", [])]
    verified = next((stable(x) for x in links if stable(x)), "")
    if verified:
        return verified
    alternate = public_link(record.get("access_url"))
    if alternate:
        return alternate
    d = primary_doi(record)
    return public_link(record.get("url")) or (f"https://doi.org/{quote(d, safe='/()')}" if d else "")


def authors_line(record):
    return ", ".join(c.get("name") or " ".join(filter(None, (c.get("firstName"), c.get("lastName"))))
                     for c in record.get("creators", []))
