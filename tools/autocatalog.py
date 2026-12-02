#!/usr/bin/env python3
"""ELM AutoCatalog: descubrimiento oficial y publicación incremental segura.

La CLI sin --publish solo descubre. El modo --publish añade únicamente
muñecas individuales identificadas explícitamente en productos oficiales.
No usa ni modifica datos personales de la app.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import html
from html.parser import HTMLParser
import json
from pathlib import Path
import re
from urllib.parse import urlparse, urlsplit
from urllib.request import Request, urlopen
from datetime import datetime, timezone
from zipfile import ZipFile, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]
HOST = "shop.mgae.com"
COLLECTIONS = ("new-l-o-l-surprise", "l-o-l-surprise", "new-series",
               "l-o-l-surprise-early-release", "l-o-l-surprise-dolls")
FORMAT = "lol-catalog-update-v1"
MAX_PAGES = 4
MAX_BYTES = 4_000_000
SOURCE_BASE = "https://shop.mgae.com"
OUT_CANDIDATES = ROOT / "autocatalog" / "candidates.json"

# Solo series ya presentes en la base certificada; jamás inventar códigos.
PATTERNS = (
    (re.compile(r"^LOL Surprise OMG Music Festival Featuring\s+(.+?)\s+[–-]\s+Fashion Doll", re.I),
     "GM-COL-MUSIC-FESTIVAL", "GM-SER-MUSIC-FESTIVAL-OMG"),
    (re.compile(r"^LOL Surprise OMG Loves Hello Kitty.*?\s+[–-]\s+([^–-]+?)\s*$", re.I),
     "GM-COL-HELLO-KITTY", "GM-SER-HELLO-KITTY-OMG"),
)
REJECT = re.compile(r"plush|house|playset|blind|surprise ball|assort|pack|furniture|calendar|bus|camper|car-pool", re.I)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def dump(data: dict | list) -> bytes:
    return (json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")


def normalized(value: str) -> str:
    import unicodedata
    value = unicodedata.normalize("NFKD", str(value))
    value = "".join(c for c in value if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", "-", value.casefold()).strip("-")


def clean_name(name: str) -> str:
    return html.unescape(name).strip().rstrip("™® ").strip()


def handle_from_url(url: str) -> str:
    bits = urlsplit(url).path.split("/")
    return bits[bits.index("products") + 1].lower() if "products" in bits and len(bits) > bits.index("products") + 1 else ""


def official_product_url(handle: str) -> str:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", handle):
        raise ValueError("Invalid official product handle")
    return f"{SOURCE_BASE}/products/{handle}"


def get_bytes(url: str) -> bytes:
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname != HOST:
        raise ValueError("Only the official MGA shop is permitted")
    req = Request(url, headers={"User-Agent": "ELM-AutoCatalog/1.0 (catalogue metadata)", "Accept": "application/json,text/html"})
    with urlopen(req, timeout=20) as response:
        redirected = urlparse(response.geturl())
        if redirected.scheme != "https" or redirected.hostname != HOST:
            raise ValueError("Official source redirected to an untrusted domain")
        blob = response.read(MAX_BYTES + 1)
    if len(blob) > MAX_BYTES:
        raise ValueError("Response exceeded size limit")
    return blob


class ProductLinks(HTMLParser):
    """HTML fallback is discovery-only; not sufficient to certify doll identity."""
    def __init__(self) -> None:
        super().__init__()
        self.links: dict[str, str] = {}
        self.current = ""
        self.text_parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        href = dict(attrs).get("href", "")
        handle = handle_from_url(href)
        if handle:
            self.current = handle
            self.text_parts = []

    def handle_data(self, data):
        if self.current:
            self.text_parts.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.current:
            title = " ".join(" ".join(self.text_parts).split())
            if title and "LOL" in title.upper():
                self.links[self.current] = title
            self.current = ""
            self.text_parts = []


def fetch_products(fetch=get_bytes) -> list[dict]:
    found: dict[str, dict] = {}
    valid_json = 0
    for collection in COLLECTIONS:
        try:
            for page in range(1, MAX_PAGES + 1):
                url = f"{SOURCE_BASE}/collections/{collection}/products.json?limit=250&page={page}"
                body = json.loads(fetch(url))
                products = body.get("products")
                if not isinstance(products, list):
                    raise ValueError("Shopify products[] missing")
                valid_json += 1
                for p in products:
                    if not isinstance(p, dict):
                        continue
                    handle = str(p.get("handle") or "").lower()
                    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", handle):
                        continue
                    title = str(p.get("title") or "")
                    if "lol" not in title.casefold():
                        continue
                    found[handle] = {
                        "handle": handle, "title": title,
                        "productId": str(p.get("id") or ""),
                        "url": official_product_url(handle),
                        "feedVerified": True,
                        "sku": str(((p.get("variants") or [{}])[0] or {}).get("sku") or "") if len(p.get("variants") or []) == 1 else "",
                        "image": str(((p.get("images") or [{}])[0] or {}).get("src") or ""),
                    }
                if len(products) < 250:
                    break
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
            # Fallback preserves discovery but cannot auto-publish from HTML titles.
            try:
                parser = ProductLinks()
                parser.feed(fetch(f"{SOURCE_BASE}/collections/{collection}").decode("utf-8"))
                for handle, title in parser.links.items():
                    found.setdefault(handle, {"handle": handle, "title": title,
                        "productId": "", "url": official_product_url(handle),
                        "feedVerified": False, "sku": "", "image": ""})
            except (OSError, ValueError, UnicodeError):
                pass
    if not found:
        raise RuntimeError("No official products fetched. Fail closed: publication blocked.")
    return sorted(found.values(), key=lambda p: p["handle"])


def individual_candidate(product: dict, catalog: dict) -> tuple[str, str, str] | None:
    title = product["title"]
    if not product.get("feedVerified") or not product.get("productId") or REJECT.search(title):
        return None
    for rx, collection_code, series_code in PATTERNS:
        match = rx.search(title)
        if match:
            name = clean_name(match.group(1))
            if not name or len(name) > 80 or normalized(name) in {"", "friends"}:
                return None
            if collection_code not in {c.get("officialCode") for c in catalog["collections"]}:
                return None
            if series_code not in {s.get("officialCode") for s in catalog["series"]}:
                return None
            return name, collection_code, series_code
    return None


def safe_image(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in {"shop.mgae.com", "cdn.shopify.com"}:
        return ""
    if "logo" in parsed.path.lower() or "/cdn/shop/" not in parsed.path.lower():
        return ""
    return url


def verified_individual_image(url: str, doll_name: str) -> str:
    """Fail closed: product packshots are not assumed to be a doll portrait."""
    trusted = safe_image(url)
    if not trusted:
        return ""
    basename = normalized(urlparse(trusted).path.rsplit("/", 1)[-1])
    token = normalized(doll_name)
    return trusted if len(token) >= 4 and token in basename else ""


def reconcile(products: list[dict], catalog: dict) -> tuple[list[dict], list[dict]]:
    dolls = catalog.get("dolls")
    if not isinstance(dolls, list) or len(dolls) < 713:
        raise ValueError("Master catalog is missing certified 713 identities")
    ids = [str(d.get("canonicalId") or "") for d in dolls]
    if len(ids) != len(set(ids)) or not all(ids):
        raise ValueError("Duplicate or blank canonicalId in original master")
    existing_pairs = {(normalized(d.get("name", "")), d.get("seriesCode")) for d in dolls}
    existing_handles = {handle_from_url(str(d.get("sourceRef") or "")) for d in dolls}
    additions, reviewed = [], []
    used = set(ids)
    for p in products:
        evidence = individual_candidate(p, catalog)
        status = "review_required"
        reason = "Product is not a uniquely identified individual doll in verified product feed"
        if p["handle"] in existing_handles:
            status, reason = "existing", "Official product URL already linked"
        elif evidence:
            name, col, series = evidence
            pair = (normalized(name), series)
            if pair in existing_pairs:
                status, reason = "existing", "Name + series already in master"
            else:
                canonical = "mga:product:" + p["productId"]
                if canonical in used or any(d.get("sourceRef") == p["url"] for d in additions):
                    status, reason = "review_required", "Ambiguous product identity"
                else:
                    row = {
                        "canonicalId": canonical, "name": name, "officialCode": None,
                        "collectionCode": col, "seriesCode": series, "releaseYear": None,
                        "rarity": None, "club": None, "recordType": "doll",
                        "manufacturerSku": p["sku"] or None,
                        "officialImage": verified_individual_image(p["image"], name),
                        "sourceRef": p["url"],
                        "origin": "official-mga-autocatalog",
                        "metadata": {"productTitle": p["title"], "productId": p["productId"],
                                     "verifiedSource": "MGA_OFFICIAL_SHOP_PRODUCT_FEED",
                                     "productImageCandidate": safe_image(p["image"]),
                                     "imageAttributionPolicy": "MATCH_DOLL_NAME_IN_FILENAME_ONLY",
                                     "officialCodeStatus": "not-published-by-manufacturer"},
                    }
                    additions.append(row)
                    existing_pairs.add(pair)
                    used.add(canonical)
                    status, reason = "automatic", "Unique named doll from official product record"
        reviewed.append({"handle": p["handle"], "title": p["title"], "url": p["url"],
                         "status": status, "reason": reason})
    return additions, reviewed



# La clasificación registra colecciones/series sin inventar personajes.
# Los códigos AUTO-* son identificadores INTERNOS, no referencias de MGA.
_FAMILY = {
    "tots": "TOTS", "lil sisters": "LILS", "baby sisters": "LILS",
    "tweens": "TWEENS", "omg": "OMG", "o.m.g.": "OMG",
}
_COLLAB = re.compile(
    r"^LOL Surprise(?: OMG)? Loves (?P<theme>.+?)\s+"
    r"(?P<family>Tots|Lil Sisters|Baby Sisters|Tweens|O\.M\.G\.|OMG)"
    r"(?=\s|[–-]|$)", re.I,
)
_THEMED = re.compile(
    r"^LOL Surprise (?P<theme>[A-Za-z0-9][\w\s.&®™-]{2,60}?)\s+"
    r"(?P<family>Tots|Lil Sisters|Baby Sisters|Tweens|O\.M\.G\.|OMG)"
    r"(?=\s|[–-]|$)", re.I,
)


def taxonomy_from_title(title: str) -> tuple[str, str, str] | None:
    """Returns (collection label, series label, family) only for explicit titles.

    This does NOT establish the identity of a surprise/blind-boxed doll.
    """
    if REJECT.search(title) or len(title) > 240:
        return None
    match = _COLLAB.match(title)
    if match:
        theme = clean_name(match.group("theme"))
        if not theme or len(theme) > 60:
            return None
        label = f"Loves {theme}"
        return (theme, f"{label} {match.group('family')}",
                _FAMILY[match.group("family").casefold()])
    match = _THEMED.match(title)
    if not match:
        return None
    theme = clean_name(match.group("theme"))
    if not theme or theme.casefold().startswith(("loves ", "omg ", "o.m.g. ")):
        return None
    collection = "Music Festival" if theme.casefold().startswith("music festival") else theme
    return (collection, f"{theme} {match.group('family')}",
            _FAMILY[match.group("family").casefold()])


# Curated equivalences of names observed in the stable certified catalog.
# Do not use fuzzy matching to create or merge canonical IDs automatically.
COLLECTION_ALIASES = {
    "spongebob-squarepants": "spongebob",
    "powerpuff-girls": "powerpuff",
}
SERIES_ALIASES = {
    "spongebob-squarepants-tots": "spongebob-tots",
    "powerpuff-girls-tots": "powerpuff-tots",
    "magic-flyers-fairies-tots": "magic-flyers-fairies",
}


def _series_key(value: str) -> str:
    """Normalize proven family and series aliases, preserving old IDs."""
    result = normalized(value).replace("-baby-sisters", "-lils")
    result = result.replace("-lil-sisters", "-lils").replace("-o-m-g", "-omg")
    result = result.removeprefix("loves-")
    return SERIES_ALIASES.get(result, result)


def discover_groups(products: list[dict], catalog: dict) -> tuple[list[dict], list[dict], list[dict]]:
    """Find catalog group metadata from verified MGA products.

    Internal codes are deterministic. Existing GM-* identities always win.
    Ambiguous product titles stay in the review queue.
    """
    current_collections = catalog.get("collections")
    current_series = catalog.get("series")
    if not isinstance(current_collections, list) or not isinstance(current_series, list):
        raise ValueError("Master collections/series arrays missing")
    col_aliases: dict[str, str] = {}
    col_codes = set()
    for row in current_collections:
        code = str(row.get("officialCode") or "")
        col_codes.add(code)
        slug = code.split("-COL-", 1)[-1] if "-COL-" in code else code
        for alias in (normalized(slug), normalized(row.get("name") or "")):
            if alias:
                col_aliases.setdefault(alias, code)

    series_keys = set()
    series_codes = set()
    for row in current_series:
        code = str(row.get("officialCode") or "")
        series_codes.add(code)
        slug = code.split("-SER-", 1)[-1] if "-SER-" in code else code
        series_keys.add(_series_key(slug))
        series_keys.add(_series_key(row.get("name") or ""))

    new_collections: list[dict] = []
    new_series: list[dict] = []
    findings: list[dict] = []
    for item in products:
        title = str(item.get("title") or "")
        evidence = taxonomy_from_title(title)
        if not evidence or not item.get("feedVerified") or not item.get("productId"):
            continue
        collection_name, series_name, family = evidence
        original_slug = normalized(collection_name)
        col_slug = COLLECTION_ALIASES.get(original_slug, original_slug)
        series_slug = _series_key(series_name)
        if not col_slug or not series_slug:
            continue
        # Generated technical codes never impersonate manufacturer codes.
        col_code = col_aliases.get(col_slug, f"AUTO-COL-{col_slug.upper()}")
        if col_code not in col_codes:
            new_collections.append({
                "officialCode": col_code,
                "name": f"L.O.L. Surprise! {'Loves ' if series_name.startswith('Loves ') else ''}{collection_name}",
                "description": "", "isActive": True, "releaseYear": None,
                "metadata": {"identifierKind": "ELM_INTERNAL", "evidenceSource": item["url"],
                             "verification": "OFFICIAL_PRODUCT_CATEGORY"},
            })
            col_codes.add(col_code)
            col_aliases[col_slug] = col_code

        series_code = f"AUTO-SER-{series_slug.upper()}"
        if series_slug not in series_keys and series_code not in series_codes:
            new_series.append({
                "officialCode": series_code, "collectionCode": col_code,
                "name": f"L.O.L. Surprise! {series_name}", "description": "",
                "isActive": True, "releaseYear": None,
                "metadata": {"identifierKind": "ELM_INTERNAL", "family": family,
                             "evidenceSource": item["url"],
                             "verification": "OFFICIAL_PRODUCT_CATEGORY"},
            })
            series_codes.add(series_code)
            series_keys.add(series_slug)
        findings.append({"productUrl": item["url"], "collection": collection_name,
                         "series": series_name, "family": family,
                         "collectionCode": col_code, "seriesKey": series_slug})
    return new_collections, new_series, findings


def next_version(previous: str) -> str:
    match = re.match(r"^(\d+)\.(\d+)\.(\d+)", previous)
    if not match:
        raise ValueError("Unexpected manifest version")
    major, minor, patch = map(int, match.groups())
    return f"{major}.{minor}.{patch + 1}-global-auto"


def publish(catalog: dict, manifest: dict, new_dolls: list[dict],
            new_collections: list[dict] | None = None,
            new_series: list[dict] | None = None) -> str:
    new_collections = new_collections or []
    new_series = new_series or []
    if not (new_dolls or new_collections or new_series):
        return ""
    previous_count = len(catalog["dolls"])
    previous_ids = {d["canonicalId"] for d in catalog["dolls"]}
    if any(d["canonicalId"] in previous_ids for d in new_dolls):
        raise ValueError("Refusing duplicate identity")
    payload = copy.deepcopy(catalog)
    version = next_version(manifest["catalogVersion"])
    old_col_codes = {c["officialCode"] for c in catalog["collections"]}
    old_series_codes = {s["officialCode"] for s in catalog["series"]}
    proposed_col_codes = [c["officialCode"] for c in new_collections]
    proposed_series_codes = [s["officialCode"] for s in new_series]
    if (len(proposed_col_codes) != len(set(proposed_col_codes))
        or len(proposed_series_codes) != len(set(proposed_series_codes))
        or old_col_codes.intersection(proposed_col_codes)
        or old_series_codes.intersection(proposed_series_codes)):
        raise ValueError("Duplicate catalog group identifiers")
    valid_col_codes = old_col_codes.union(proposed_col_codes)
    if any(s.get("collectionCode") not in valid_col_codes for s in new_series):
        raise ValueError("Orphan new series: collection missing")
    payload["collections"].extend(new_collections)
    payload["series"].extend(new_series)
    payload["dolls"].extend(new_dolls)
    payload.update({"format": FORMAT, "schemaVersion": 2, "catalogVersion": version,
                    "publishedAt": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
                    "notes": f"AutoCatalog: {len(new_dolls)} dolls, {len(new_collections)} collections and {len(new_series)} series."})
    ids = [d["canonicalId"] for d in payload["dolls"]]
    if len(set(ids)) != len(ids) or len(ids) < previous_count:
        raise ValueError("Refusing identity corruption")
    for field in ("collections", "series", "accessories", "dollAccessories", "relations", "tags", "dollTags", "replaceImages"):
        if not isinstance(payload.get(field), list):
            raise ValueError("Missing compatible catalog array: " + field)
    raw = dump(payload)
    package_path = f"packages/{version}/catalog_package.zip"
    data_path = f"catalog.{version}.json"
    package_folder = ROOT / "packages" / version
    package_folder.mkdir(parents=True, exist_ok=False)
    (package_folder / "catalog.json").write_bytes(raw)
    (ROOT / data_path).write_bytes(raw)
    with ZipFile(ROOT / package_path, "w", compression=ZIP_DEFLATED) as zf:
        zf.writestr("catalog.json", raw)
    with ZipFile(ROOT / package_path) as zf:
        if zf.namelist() != ["catalog.json"] or zf.read("catalog.json") != raw:
            raise ValueError("Package verification failed")
    package_hash = sha256((ROOT / package_path).read_bytes())
    catalog_hash = sha256(raw)
    updated = copy.deepcopy(manifest)
    root_url = "https://raw.githubusercontent.com/eduardolumena-prog/catalogo_lol_updates/main/"
    updated.update({
        "baseCount": previous_count, "baseVersion": manifest["catalogVersion"],
        "catalogFile": data_path, "catalogPath": data_path, "catalogSha256": catalog_hash,
        "catalogUrl": root_url + data_path, "catalogVersion": version,
        "downloadUrl": root_url + package_path, "packageFile": package_path,
        "packageUrl": root_url + package_path, "zipUrl": root_url + package_path,
        "format": FORMAT, "schemaVersion": 2, "sha256": package_hash,
        "newRecords": len(new_dolls), "newCollections": len(new_collections),
        "newSeries": len(new_series), "recordCount": len(payload["dolls"]),
        "publishedAt": payload["publishedAt"], "notes": payload["notes"],
        "metadata": {"generatedBy": "ELM_AUTOCATALOG", "dollCount": len(payload["dolls"]),
                     "canonicalIdCount": len(ids), "catalogJsonSha256": catalog_hash},
    })
    (ROOT / "manifest.json").write_bytes(dump(updated))
    return version


def main() -> None:
    cli = argparse.ArgumentParser()
    cli.add_argument("--publish", action="store_true", help="Build a full compatible release for verified dolls")
    args = cli.parse_args()
    manifest = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))
    catalog_path = ROOT / manifest["catalogFile"]
    if catalog_path.parent != ROOT:
        raise ValueError("Unsafe catalog path in manifest")
    raw = catalog_path.read_bytes()
    if sha256(raw) != manifest.get("catalogSha256"):
        raise ValueError("Certified source catalog SHA-256 does not match manifest")
    catalog = json.loads(raw)
    if len(catalog["dolls"]) != int(manifest["recordCount"]):
        raise ValueError("Manifest count differs from certified source")
    products = fetch_products()
    additions, reviews = reconcile(products, catalog)
    new_collections, new_series, group_evidence = discover_groups(products, catalog)
    OUT_CANDIDATES.parent.mkdir(parents=True, exist_ok=True)
    OUT_CANDIDATES.write_bytes(dump({"source": SOURCE_BASE, "productCount": len(products),
                                     "candidates": [r for r in reviews if r["status"] != "existing"],
                                     "taxonomyEvidence": group_evidence,
                                     "proposedCollections": new_collections,
                                     "proposedSeries": new_series}))
    version = (publish(catalog, manifest, additions, new_collections, new_series)
               if args.publish else "")
    print(json.dumps({"productsSeen": len(products),
                      "verifiedJsonProducts": sum(1 for p in products if p.get("feedVerified")),
                      "verifiedNewDolls": len(additions),
                      "reviewRequired": sum(r["status"] == "review_required" for r in reviews),
                      "newCollections": len(new_collections), "newSeries": len(new_series),
                      "publishedVersion": version or None}, ensure_ascii=False))


if __name__ == "__main__":
    main()
