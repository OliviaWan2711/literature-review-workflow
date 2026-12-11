"""Free scholarly metadata sources. OpenAlex calls pass through one host-wide gate."""
import csv
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re
import time
from urllib.parse import quote, urljoin, urlsplit
import os

from common import Problem, HTTPProblem, credential, digest, endpoint, json_request, lock, now, read, request, write
from records import doi, from_crossref, from_openalex, from_s2, location

OA = "https://api.openalex.org"
S2 = "https://api.semanticscholar.org/graph/v1"
XR = "https://api.crossref.org"
UP = "https://api.unpaywall.org"
OA_FIELDS = ("id,doi,display_name,type,publication_date,publication_year,authorships,language,"
             "biblio,primary_location,locations,open_access,abstract_inverted_index,cited_by_count,"
             "fwci,citation_normalized_percentile,referenced_works,related_works,content_urls,is_retracted")
S2_FIELDS = "paperId,title,externalIds,year,publicationDate,authors,abstract,venue,journal,citationCount,publicationTypes,openAccessPdf"
PRICES = {"singleton": Decimal("0"), "list": Decimal(".0001"), "search": Decimal(".001"),
          "semantic": Decimal(".001"), "content": Decimal(".01")}
OA_ID = re.compile(r"^W[0-9]+$")
ACCOUNT_LOCK = Path("/tmp") / f"ssls-openalex-{os.getuid()}"


def money(value):
    try:
        number = Decimal(str(value))
        if number.is_finite() and number >= 0:
            return number
    except (InvalidOperation, ValueError):
        pass
    raise Problem("OpenAlex cost or budget could not be verified")


class OpenAlex:
    def __init__(self, config, net=request, lockdir=ACCOUNT_LOCK):
        self.config = config
        self.key = credential("OPENALEX_API_KEY")
        self.net = net
        self.lockdir = lockdir
        try:
            lockdir.mkdir(mode=0o700, parents=True, exist_ok=True)
        except OSError:
            raise Problem("OpenAlex budget lock directory is unavailable") from None
        if lockdir.is_symlink() or lockdir.stat().st_uid != os.getuid() or lockdir.stat().st_mode & 0o077:
            raise Problem("OpenAlex budget lock directory is not private")
        self.headers = {"Authorization": "Bearer " + self.key} if self.key else {}
        self.info = {}

    def _status(self):
        if self.key:
            # Free status probe. Never persist the raw response, which echoes the key.
            body, _ = self.net(OA + "/rate-limit", headers=self.headers, limit=128_000)
            try:
                response = json.loads(body)["rate_limit"]
                total = money(response["daily_budget_usd"])
                used = money(response["daily_used_usd"])
                left = money(response["daily_remaining_usd"])
                prepaid = money(response["prepaid_balance_usd"])
                reset = response["resets_at"]
                costs = response["endpoint_costs_usd"]
                rate = response["per_second_limits"]["all_requests"]
                if not isinstance(reset, str) or not reset or not isinstance(costs, dict) or not isinstance(rate, int) or rate < 1:
                    raise ValueError()
            except (KeyError, TypeError, ValueError):
                raise Problem("OpenAlex account response does not establish current budget/cost") from None
            if total != 1 or prepaid != 0 or used > total or left > total or used + left > total:
                raise Problem("OpenAlex account has prepaid funds, a non-free budget or inconsistent data")
            kind = "verified-free-account"
        else:
            # The official singleton is free. The anonymous /rate-limit endpoint returns 401.
            _, headers = self.net(OA + "/works/W3038568908?select=id", limit=128_000)
            try:
                total = money(headers["X-RateLimit-Limit"]) / 10000
                left = money(headers["X-RateLimit-Remaining"]) / 10000
                seconds = int(headers["X-RateLimit-Reset"])
                if money(headers["X-RateLimit-Credits-Used"]) != 0 or total != Decimal(".10") or left > total or seconds < 0:
                    raise ValueError()
            except (KeyError, TypeError, ValueError):
                raise Problem("OpenAlex anonymous quota headers could not be verified") from None
            used, reset, costs, rate = total - left, now()[:10], PRICES, 10
            prepaid, kind = Decimal(0), "anonymous"
        fraction = money(self.config["free_fraction"])
        if not 0 < fraction <= 1:
            raise Problem("OpenAlex free_fraction must be greater than 0 and at most 1")
        self.info = {"mode": kind, "daily_budget_usd": total, "daily_used_usd": used,
                     "daily_remaining_usd": left, "prepaid_balance_usd": prepaid,
                     "safe_remaining_usd": max(Decimal(0), min(total * fraction - used, left - total * (1-fraction))),
                     "reset": reset, "all_rps": rate}
        if not self.key:
            self.info["resets_in_seconds"] = seconds
        return costs

    def status(self):
        with lock(self.lockdir / "account.lock"):
            self._status()
            return self.info

    def call(self, path, params=None, *, content=False, limit=16 * 1024**2):
        params = params or {}
        if content:
            if not self.key or not self.config["cached_pdf"] or not re.fullmatch(r"/works/W\d+\.pdf", path) or params:
                raise Problem("OpenAlex cache download is disabled or lacks a configured key")
            base, kind = "https://content.openalex.org", "content"
        elif path == "/works" and set(params) <= {"select", "search", "search.title", "search.semantic", "filter", "sort", "page", "per_page", "cursor"}:
            base = OA
            kind = "semantic" if "search.semantic" in params else "search" if (
                "search" in params or "search.title" in params or re.search(r"\.search\s*:", params.get("filter", ""))
            ) else "list"
        elif re.fullmatch(r"/works/(?:W\d+|https://doi\.org/10\.\d{4,9}/[^?#]+)", path) and set(params) <= {"select"}:
            base, kind = OA, "singleton"
        else:
            raise Problem("OpenAlex request is outside the known operation set")
        with lock(self.lockdir / "account.lock"):
            costs = self._status()
            cost = money(costs.get(kind))
            if cost != PRICES[kind]:
                raise Problem("OpenAlex runtime price differs from the reviewed price")
            identity = digest((self.key or "anonymous").encode())[:20]
            journal = self.lockdir / f"{identity}.json"
            ledger = read(journal, {})
            if ledger.get("reset") != self.info["reset"]:
                ledger = {"reset": self.info["reset"], "pdf_usd": "0"}
            if ledger.get("pending"):
                # A terminated process might have sent the call. Wait for runtime usage
                # to reconcile or the balance window to reset before spending further.
                previous = ledger["pending"]
                if self.info["daily_used_usd"] < money(previous["used"]) + money(previous["cost"]):
                    raise Problem("Previous OpenAlex request is unsettled until account balance reconciles or resets")
                ledger.pop("pending")
                write(journal, ledger)
            if ledger.get("hold"):
                raise Problem("OpenAlex is paused for this budget window after an unreconciled response")
            # A recent successful response may reflect a debit before the
            # subsequent status read does. Never take that lag as new budget.
            remaining = self.info["daily_remaining_usd"]
            if "remaining" in ledger:
                remaining = min(remaining, money(ledger["remaining"]))
            reserve = self.info["daily_budget_usd"] * (1 - money(self.config["free_fraction"]))
            self.info["safe_remaining_usd"] = max(Decimal(0), min(self.info["safe_remaining_usd"], remaining - reserve))
            if cost and cost > self.info["safe_remaining_usd"]:
                raise Problem("OpenAlex free budget safety stop")
            if content:
                share = money(self.config["pdf_daily_share"])
                if share > 1 or money(ledger["pdf_usd"]) + cost > self.info["daily_budget_usd"] * share:
                    raise Problem("OpenAlex cached PDF sub-budget stop")
                ledger["pdf_usd"] = str(money(ledger["pdf_usd"]) + cost)
            if cost:
                used = max(self.info["daily_used_usd"], self.info["daily_budget_usd"] - remaining)
                ledger["pending"] = {"cost": str(cost), "used": str(used)}
                write(journal, ledger)
            try:
                if kind == "semantic":
                    time.sleep(1.05)
                body, headers = self.net(endpoint(base, path, params), headers=self.headers, limit=limit)
            except HTTPProblem as exc:
                # Documented OpenAlex error responses are free. A connection
                # failure without a response keeps the pending reservation.
                if cost and 400 <= exc.status < 600:
                    ledger.pop("pending", None)
                    write(journal, ledger)
                raise
            # Runtime cost header is in credits, 10,000 per USD.
            try:
                actual = money(headers["X-RateLimit-Credits-Used"]) / 10000
                if actual != cost:
                    raise Problem("OpenAlex reported an unexpected charge")
                reconcile = money(headers["X-RateLimit-Remaining"]) / 10000
                if reconcile > remaining - cost:
                    raise Problem("OpenAlex reported an inconsistent remaining balance")
            except (KeyError, Problem):
                ledger["hold"] = True
                write(journal, ledger)
                raise Problem("OpenAlex response cost or balance could not be reconciled") from None
            ledger.pop("pending", None)
            ledger["remaining"] = str(reconcile)
            write(journal, ledger)
            self.info["request_actual_usd"] = actual
            self.info["response_remaining_usd"] = reconcile
            self.info["safe_remaining_usd"] = max(Decimal(0), min(self.info["safe_remaining_usd"] - cost, reconcile - reserve))
            self.info["pdf_usd_reserved"] = money(ledger["pdf_usd"])
            if content:
                return body
            try:
                return json.loads(body)
            except ValueError:
                raise Problem("OpenAlex returned invalid JSON") from None


def cached(cache, identifier, days, fn):
    path = cache / (digest(json.dumps(identifier, sort_keys=True).encode()) + ".json")
    if path.is_file() and time.time() - path.stat().st_mtime < days * 86400:
        return read(path), True
    result = fn()
    write(path, result)
    return result, False


def works_list(data, route):
    if not isinstance(data, dict) or not isinstance(data.get(route), list):
        raise Problem("Malformed source list response")
    return data[route]


class Sources:
    def __init__(self, settings, cache):
        self.settings = settings
        self.cache = cache
        self._oa = None

    @property
    def oa(self):
        if self._oa is None:
            self._oa = OpenAlex(self.settings["openalex"])
        return self._oa

    def search(self, query):
        return cached(self.cache, query, self.settings["cache_days"], lambda: self._search(query))

    def _search(self, q):
        source, op, text = q["source"], q["op"], q.get("text", "")
        size = q["limit"]
        if source == "openalex":
            params = {"select": OA_FIELDS}
            if op == "doi" and (d := doi(text)):
                obj = self.oa.call("/works/https://doi.org/" + quote(d, safe="/()"), params)
                return {"records": [from_openalex(obj)], "spend": dict(self.oa.info)}
            params.update({"per_page": min(size, 50 if op == "semantic" else 100), "page": q.get("page", 1)})
            if q.get("cursor"):
                params.pop("page")
                params["cursor"] = q["cursor"]
            filters = q.get("filter", "")
            if op in ("search", "title", "semantic") and text.strip():
                params[{"search": "search", "title": "search.title", "semantic": "search.semantic"}[op]] = text
            elif op == "forward" and OA_ID.fullmatch(text):
                filters = ",".join(filter(None, ("cites:" + text, filters)))
            elif op == "ids" and all(OA_ID.fullmatch(x) for x in text.split("|")) and len(text.split("|")) <= 100:
                filters = ",".join(filter(None, ("openalex_id:" + text, filters)))
            elif op != "filter" or not filters:
                raise Problem("Unsupported OpenAlex operation or malformed query")
            if filters:
                params["filter"] = filters
            if q.get("sort"):
                params["sort"] = q["sort"]
            obj = self.oa.call("/works", params)
            return {"records": [from_openalex(x) for x in works_list(obj, "results")],
                    "next_cursor": (obj.get("meta") or {}).get("next_cursor"),
                    "total": (obj.get("meta") or {}).get("count"), "spend": dict(self.oa.info)}
        if source == "s2":
            token = credential("S2_API_KEY")
            headers = {"x-api-key": token} if token else {}
            with lock(ACCOUNT_LOCK / "s2.lock"):
                if token:
                    time.sleep(1.05)
                if op == "doi" and (d := doi(text)):
                    obj, _ = json_request(endpoint(S2, "/paper/DOI:" + quote(d, safe="/()"), {"fields": S2_FIELDS}),
                                          headers=headers, retry=1)
                    return {"records": [from_s2(obj)]}
                if op not in ("search", "citations", "references"):
                    raise Problem("Unsupported Semantic Scholar operation")
                params = {"limit": min(size, 100), "offset": (q.get("page", 1)-1)*min(size, 100), "fields": S2_FIELDS}
                if op == "search":
                    path = "/paper/search"
                    params["query"] = text
                else:
                    if not re.fullmatch(r"[a-fA-F0-9]{40}", text):
                        raise Problem("Semantic Scholar citation expansion requires a paper ID")
                    path = "/paper/" + text + "/" + op
                obj, _ = json_request(endpoint(S2, path, params), headers=headers, retry=1)
                if "data" not in obj and obj.get("total") == 0:
                    return {"records": [], "total": 0}
                field = {"citations": "citingPaper", "references": "citedPaper"}.get(op)
                items = works_list(obj, "data")
                return {"records": [from_s2(w) for row in items if (w := row.get(field) if field else row)],
                        "total": obj.get("total")}
        if source == "crossref":
            email = credential("CROSSREF_EMAIL")
            params = {"mailto": email} if email else {}
            if op == "doi" and (d := doi(text)):
                obj, _ = json_request(endpoint(XR, "/works/" + quote(d, safe="/()"), params), retry=1)
                return {"records": [from_crossref(obj["message"])]}
            if op != "title":
                raise Problem("Crossref is reserved for DOI and bibliographic verification")
            params.update({"query.bibliographic": text, "rows": min(size, 10)})
            obj, _ = json_request(endpoint(XR, "/works", params), retry=1)
            return {"records": [from_crossref(x) for x in obj["message"]["items"]]}
        if source == "openlibrary" and op in ("title", "isbn"):
            from records import creator
            root = "https://openlibrary.org"
            if op == "isbn":
                if not re.fullmatch(r"[\dXx-]{10,17}", text):
                    raise Problem("Enter an Open Library ISBN")
                url = root + "/isbn/" + quote(text) + ".json"
                try:
                    edition, _ = json_request(url, retry=1)
                except HTTPProblem as exc:
                    dest = urlsplit(urljoin(root, exc.location or ""))
                    if (exc.status not in (301, 302, 307, 308) or dest.scheme != "https" or
                            dest.netloc != "openlibrary.org" or dest.query or not
                            re.fullmatch(r"/books/OL\d+M\.json", dest.path)):
                        raise
                    edition, _ = json_request(root + dest.path, retry=1)
                names = []
                for author in edition.get("authors", [])[:5]:
                    path = author.get("key", "")
                    if re.fullmatch(r"/authors/OL\d+A", path):
                        time.sleep(1.05)
                        try:
                            data, _ = json_request(root + path + ".json", retry=1)
                        except Problem:
                            continue
                        if data.get("name"):
                            names.append(creator(data["name"]))
                return {"records": [{"title": edition.get("title"), "date": edition.get("publish_date"),
                                     "creators": names, "itemType": "book", "ISBN": text,
                                     "publisher": (edition.get("publishers") or [""])[0],
                                     "url": root + edition["key"]}]}
            params = {"limit": min(size, 10), "fields": "key,title,author_name,first_publish_year", "title": text}
            obj, _ = json_request(endpoint(root, "/search.json", params), retry=1)
            return {"records": [{"title": w.get("title"), "date": str(w.get("first_publish_year") or ""),
                                 "itemType": "book", "creators": [creator(n) for n in w.get("author_name", [])],
                                 "url": root + w["key"]} for w in works_list(obj, "docs")]}
        raise Problem("Unsupported source or operation")

    def unpaywall(self, identifier):
        d = doi(identifier)
        email = credential("UNPAYWALL_EMAIL")
        if not d or not email:
            return []
        def fetch():
            obj, _ = json_request(endpoint(UP, "/v2/" + quote(d, safe="/()"), {"email": email}), retry=1)
            if doi(obj.get("doi")) != d:
                raise Problem("Unpaywall returned a different DOI")
            rows = [location(x.get("url_for_pdf"), x.get("url_for_landing_page"), x.get("version"), "Unpaywall")
                    for x in (obj.get("oa_locations") or [])]
            return [x for x in rows if x]
        return cached(self.cache, ["unpaywall", d], self.settings["cache_days"], fetch)[0]
