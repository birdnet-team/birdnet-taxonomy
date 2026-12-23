"""
Shared utilities for the BirdNET+ Taxonomy pipeline.

Provides common infrastructure used by all collectors and build steps:
  - Path constants (ROOT, RAW_DIR)
  - RateLimiter (thread-safe token-bucket)
  - Atomic JSON load/save
  - Graceful shutdown handling (SIGINT)
  - HTTP request caching (disk-backed)
"""

import functools
import hashlib
import csv
from urllib.parse import unquote
import json
import os
import re
import unicodedata
import signal
import threading
import time
from pathlib import Path

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = ROOT / "raw_data"
MANUAL_ALIASES_FILE = ROOT / "overrides" / "species_aliases.csv"
REJECTED_ALIASES_FILE = ROOT / "overrides" / "rejected_species_aliases.csv"
DESCRIPTION_OVERRIDES_FILE = ROOT / "overrides" / "description_overrides.csv"
MANUAL_SOUND_CLASSES_FILE = ROOT / "overrides" / "sound_classes.csv"

USER_AGENT = "BirdNET Species Metadata Crawler (https://github.com/birdnet-team/birdnet-taxonomy)"


# ---------------------------------------------------------------------------
# Graceful shutdown
# ---------------------------------------------------------------------------

_shutdown_event = threading.Event()


def setup_shutdown():
    """Install SIGINT handler for graceful shutdown.

    First Ctrl-C sets the event; second forces exit.
    Returns the Event so callers can check `is_set()`.
    """
    def _handler(sig, frame):
        if _shutdown_event.is_set():
            raise SystemExit(1)
        _shutdown_event.set()
        print("\n⏎ Interrupt received — finishing current work and saving...")

    signal.signal(signal.SIGINT, _handler)
    return _shutdown_event


def is_shutting_down() -> bool:
    """Check whether a graceful shutdown has been requested."""
    return _shutdown_event.is_set()


# ---------------------------------------------------------------------------
# Rate limiter
# ---------------------------------------------------------------------------

class RateLimiter:
    """Token-bucket rate limiter (thread-safe)."""

    def __init__(self, rps: float):
        self._interval = 1.0 / rps
        self._lock = threading.Lock()
        self._next = 0.0

    def acquire(self):
        with self._lock:
            now = time.monotonic()
            if now < self._next:
                time.sleep(self._next - now)
            self._next = max(now, self._next) + self._interval


# ---------------------------------------------------------------------------
# Atomic JSON I/O
# ---------------------------------------------------------------------------

def load_json(path: Path) -> dict:
    """Load a JSON file, returning {} if it doesn't exist."""
    if path.exists():
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_json(data, path: Path):
    """Atomically write data to a JSON file.

    Writes to a .tmp file, flushes, fsyncs, then renames — so the file
    is never in a half-written state.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


_FULL_SPECIES_NAME_RE = re.compile(r"^[A-Z][A-Za-z.-]+ [a-z][A-Za-z.-]+$")
_BAD_DISPLAY_NAME_CHARS_RE = re.compile(r"[\(\)\[\]\{\}/\\<>|=（）［］／＝]")


def is_full_species_name(name: str) -> bool:
    """Return True for canonical binomial species names only."""
    return bool(_FULL_SPECIES_NAME_RE.match((name or "").strip()))


def is_clean_scientific_name(name: str) -> bool:
    """Return True for final scientific names allowed in metadata."""
    clean = (name or "").strip()
    if not clean or "." in clean or _BAD_DISPLAY_NAME_CHARS_RE.search(clean):
        return False
    return is_full_species_name(clean)


def is_clean_common_name(name: str) -> bool:
    """Return True for final common names allowed in metadata."""
    clean = (name or "").strip()
    if not clean or _BAD_DISPLAY_NAME_CHARS_RE.search(clean):
        return False
    # Private-use and unassigned code points are broken text.
    if any(unicodedata.category(c) in ("Co", "Cn") for c in clean):
        return False
    return not re.search(r"\s{2,}", clean)


def same_epithet_stem(a: str, b: str) -> bool:
    """True if two epithets differ at most by a Latin gender/case ending
    (badius/badia, caffer/caffra, agilis/agile)."""
    a, b = a.lower(), b.lower()
    common = 0
    for x, y in zip(a, b):
        if x != y:
            break
        common += 1
    return common >= 3 and common >= min(len(a), len(b)) - 2


def related_species_names(a: str, b: str) -> bool:
    """Same genus, or a genus transfer keeping the epithet stem."""
    ga, ea = a.split()[:2]
    gb, eb = b.split()[:2]
    return ga == gb or same_epithet_stem(ea, eb)


# Xeno-Canto match methods trusted to link a species to an unrelated name
# (new genus and epithet): Wikidata's XC ID for the item, a known synonym,
# or an exact English name within the species' XC group.
TRUSTED_XC_METHODS = frozenset({"wikidata", "synonym", "english"})


def xc_record_method(rec: dict) -> str:
    """How an xc_data.json entry was resolved ("" if recorded before methods were)."""
    return rec.get("method") or ("synonym" if rec.get("matched_name") else "")


@functools.lru_cache(maxsize=1)
def load_rejected_species_aliases() -> dict[str, set[str]]:
    """Reviewed false cross-species name matches, even if a source claims them."""
    rejected: dict[str, set[str]] = {}
    with REJECTED_ALIASES_FILE.open(encoding="utf-8", newline="") as f:
        for line, row in enumerate(csv.DictReader(f), start=2):
            sci = (row.get("scientific_name") or "").strip()
            alias = (row.get("alias") or "").strip()
            if (not is_clean_scientific_name(sci) or not is_clean_scientific_name(alias)
                    or sci == alias):
                raise ValueError(f"{REJECTED_ALIASES_FILE}:{line}: invalid rejection")
            if not (row.get("source") or "").strip() or alias in rejected.get(sci, ()):
                raise ValueError(f"{REJECTED_ALIASES_FILE}:{line}: missing source or duplicate rejection")
            rejected.setdefault(sci, set()).add(alias)
    return rejected


def is_rejected_species_alias(sci: str, candidate: str) -> bool:
    return (candidate or "").strip() in load_rejected_species_aliases().get(sci, ())


def without_rejected_aliases(sci: str, record: dict) -> dict:
    """Remove reviewed false matches from a cached record without mutating it."""
    if sci not in load_rejected_species_aliases():
        return record
    record = dict(record)
    for field in ("source_names", "scientific_name_aliases", "xc_aliases"):
        if field in record:
            record[field] = [a for a in (record[field] or [])
                             if not is_rejected_species_alias(sci, a)]
    if is_rejected_species_alias(sci, record.get("xc_name", "")):
        record["xc_name"] = ""
    return record


def clean_aliases(names: list[str] | tuple[str, ...] | set[str]) -> list[str]:
    """Filter and dedupe alternate scientific names for final metadata."""
    result: list[str] = []
    seen: set[str] = set()
    for raw in names or []:
        name = (raw or "").strip()
        if not is_clean_scientific_name(name) or name in seen:
            continue
        seen.add(name)
        result.append(name)
    return result


def load_avilist_species(csv_path: Path) -> dict[str, dict]:
    """Load species-rank AviList rows keyed by scientific name."""
    species: dict[str, dict] = {}
    if not csv_path.exists():
        return species
    with open(csv_path, encoding="utf-8") as f:
        reader = csv.DictReader(f, delimiter=";")
        # AviList versions the Clements column name (e.g. _v2024, _v2025);
        # resolve it by prefix so a new release doesn't silently drop names.
        clements_col = next(
            (c for c in (reader.fieldnames or []) if c.startswith("English_name_Clements")),
            "English_name_Clements_v2025",
        )
        for row in reader:
            if row.get("Taxon_rank") != "species":
                continue
            sci = (row.get("Scientific_name") or "").strip()
            if not is_clean_scientific_name(sci):
                continue
            species[sci] = {
                "taxon_group": "Aves",
                "inat_id": None,
                "preferred_common_name": (
                    row.get("English_name_AviList")
                    or row.get(clements_col)
                    or ""
                ).strip(),
                "ebird_code": (row.get("Species_code_Cornell_Lab") or "").strip(),
            }
    return species


def load_canonical_species(cfg: dict | None = None,
                           group: str = "") -> dict[str, dict]:
    """Load the broadest available canonical species worklist.

    Prefers raw_data/taxonomy.json because it reflects build inclusion rules.
    Falls back to raw_data/inat_data.json plus AviList species when taxonomy is
    unavailable.
    """
    taxonomy_path = RAW_DIR / "taxonomy.json"
    species: dict[str, dict] = {}
    manual_aliases = load_manual_species_aliases()
    if taxonomy_path.exists():
        taxonomy = load_json(taxonomy_path)
        for sci, rec in taxonomy.items():
            if not is_clean_scientific_name(sci):
                continue
            if group and rec.get("taxon_group") != group:
                continue
            species[sci] = _with_manual_aliases(sci, rec, manual_aliases)
        return species

    inat_path = RAW_DIR / "inat_data.json"
    if inat_path.exists():
        inat = load_json(inat_path)
        for sci, rec in inat.items():
            if not is_clean_scientific_name(sci) or not rec.get("is_active", True):
                continue
            if group and rec.get("taxon_group") != group:
                continue
            species[sci] = _with_manual_aliases(sci, rec, manual_aliases)

    csv_name = (cfg or {}).get("avilist", {}).get("csv_file", "")
    if csv_name and (not group or group == "Aves"):
        for sci, rec in load_avilist_species(RAW_DIR / csv_name).items():
            if not group or rec.get("taxon_group") == group:
                species.setdefault(sci, _with_manual_aliases(sci, rec, manual_aliases))

    return species


def shared_id_species(existing: dict, field: str) -> set[str]:
    """Species whose cached ID in `field` is also cached for another species.

    After a split, external sites (observation.org, Macaulay) may have returned
    the parent's ID for the daughter species; such entries need re-resolving.
    """
    owners: dict[str, list[str]] = {}
    for sci, rec in existing.items():
        value = (rec or {}).get(field)
        if value not in (None, ""):
            owners.setdefault(str(value), []).append(sci)
    return {sci for names in owners.values() if len(names) > 1 for sci in names}


def load_manual_sound_classes() -> list[dict]:
    """Load the reviewed non-species sound classes.

    `aliases` and `scientific_aliases` are `|`-separated in the CSV.
    """
    rows: list[dict] = []
    with MANUAL_SOUND_CLASSES_FILE.open(encoding="utf-8", newline="") as f:
        for line_no, raw in enumerate(csv.DictReader(f), start=2):
            row = {key: (value or "").strip() for key, value in raw.items()}
            if not row.get("name") or not row.get("group"):
                raise ValueError(
                    f"{MANUAL_SOUND_CLASSES_FILE}: line {line_no}: name and group are required"
                )
            if not is_clean_common_name(row["name"]):
                raise ValueError(
                    f"{MANUAL_SOUND_CLASSES_FILE}: line {line_no}: invalid name '{row['name']}'"
                )
            for field in ("aliases", "scientific_aliases"):
                row[field] = [value for value in row.get(field, "").split("|") if value]
            rows.append(row)
    return rows


def load_description_overrides() -> list[dict]:
    """Load reviewed description fixes, which survive any crawl or rebuild.

    reject_article: a Wikipedia article is not about this species. With find
    set, only the article of that title; otherwise any article in the locale.
    replace: a literal text fix in the published description.
    """
    if not DESCRIPTION_OVERRIDES_FILE.exists():
        return []
    rows: list[dict] = []
    seen: set[tuple] = set()
    with DESCRIPTION_OVERRIDES_FILE.open(encoding="utf-8", newline="") as f:
        for line_no, row in enumerate(csv.DictReader(f), start=2):
            row = {k: (v or "").strip() for k, v in row.items()}
            key = (row["scientific_name"], row["locale"], row["action"], row["find"])
            if row["action"] not in ("reject_article", "replace"):
                raise ValueError(f"{DESCRIPTION_OVERRIDES_FILE}: line {line_no}: "
                                 f"unknown action '{row['action']}'")
            if not row["scientific_name"] or not row["locale"]:
                raise ValueError(f"{DESCRIPTION_OVERRIDES_FILE}: line {line_no}: "
                                 "scientific_name and locale are required")
            if row["action"] == "replace" and not row["find"]:
                raise ValueError(f"{DESCRIPTION_OVERRIDES_FILE}: line {line_no}: "
                                 "replace needs find")
            if key in seen:
                raise ValueError(f"{DESCRIPTION_OVERRIDES_FILE}: line {line_no}: duplicate row")
            seen.add(key)
            rows.append(row)
    return rows


def rejected_articles() -> dict[str, dict[str, str]]:
    """Species → locale → rejected article title ("" for any article)."""
    rejected: dict[str, dict[str, str]] = {}
    for row in load_description_overrides():
        if row["action"] == "reject_article":
            rejected.setdefault(row["scientific_name"], {})[row["locale"]] = row["find"]
    return rejected


def strip_rejected_articles(wiki: dict, rejected: dict[str, dict[str, str]]) -> None:
    """Remove rejected articles from Wikipedia data, in place."""
    for sci, locales in rejected.items():
        rec = wiki.get(sci)
        if not rec:
            continue
        for loc, title in locales.items():
            url = unquote((rec.get("wikipedia_urls") or {}).get(loc, "")).replace("_", " ")
            if title and not url.endswith(f"/{title}"):
                continue
            for field in ("extracts", "wikipedia_urls", "extract_sources"):
                (rec.get(field) or {}).pop(loc, None)
            if loc == "en":
                for field in ("title", "extract", "description"):
                    rec.pop(field, None)


def load_manual_species_aliases() -> dict[str, list[str]]:
    """Load reviewed species aliases for collector fallback lookups."""
    if not MANUAL_ALIASES_FILE.exists():
        return {}
    aliases: dict[str, list[str]] = {}
    with MANUAL_ALIASES_FILE.open(encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            sci = (row.get("scientific_name") or "").strip()
            alias = (row.get("alias") or "").strip()
            if (not is_clean_scientific_name(sci) or not is_clean_scientific_name(alias)
                    or is_rejected_species_alias(sci, alias)):
                continue
            aliases.setdefault(sci, []).append(alias)
    return {sci: clean_aliases(values) for sci, values in aliases.items()}


def _with_manual_aliases(
    sci: str,
    rec: dict,
    manual_aliases: dict[str, list[str]],
) -> dict:
    rec = without_rejected_aliases(sci, rec)
    aliases = clean_aliases([
        *(rec.get("scientific_name_aliases", []) or []),
        *manual_aliases.get(sci, []),
    ])
    aliases = [a for a in aliases if not is_rejected_species_alias(sci, a)]
    if not aliases:
        return rec
    merged = dict(rec)
    merged["scientific_name_aliases"] = aliases
    return merged


# ---------------------------------------------------------------------------
# HTTP request cache (disk-backed)
# ---------------------------------------------------------------------------

_REQUEST_CACHE_DIR = RAW_DIR / ".request_cache"


def cache_key(prefix: str, data: str) -> Path:
    """Build a cache file path from a prefix and hashable data string."""
    h = hashlib.sha256(data.encode("utf-8")).hexdigest()[:16]
    return _REQUEST_CACHE_DIR / f"{prefix}_{h}.json"


def cache_get(key: Path):
    """Return cached JSON value or None if not cached."""
    if key.exists():
        with open(key, encoding="utf-8") as f:
            return json.load(f)
    return None


def cache_put(key: Path, value):
    """Write a JSON-serialisable value to the cache."""
    _REQUEST_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = key.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False)
    os.replace(tmp, key)


# ---------------------------------------------------------------------------
# Shared constants
# ---------------------------------------------------------------------------

# Normalize locale codes across sources to canonical forms.
LOCALE_NORMALIZE: dict[str, str] = {
    "nb": "no",
    "pt-br": "pt",
    # Region variants use an underscore, like eBird's es_ES and pt_PT.
    "zh-cn": "zh_CN",  # Wikidata
    "zh-CN": "zh_CN",  # iNat
}

# Acceptable photo licenses (CC variants, public domain). GFDL is left out:
# it requires its full text with every copy.
ACCEPTABLE_LICENSES = frozenset({
    "cc0", "cc-by", "cc-by-sa", "cc-by-nc", "cc-by-nc-sa",
    "cc-by-nd", "cc-by-nc-nd", "pd",
})

# No-derivatives licenses: the photo may be resized, but not cropped.
ND_LICENSES = frozenset({"cc-by-nd", "cc-by-nc-nd"})


def photo_usable(license_code: str, width: int | None, height: int | None) -> bool:
    """A photo's license allows the way the image step uses it. An ND photo
    is usable only if it already has the output aspect ratio, within
    `images.nd_aspect_tolerance`, so the image step only resizes it."""
    if license_code not in ACCEPTABLE_LICENSES:
        return False
    if license_code not in ND_LICENSES:
        return True
    if not width or not height:
        return False
    target, tolerance = _nd_aspect()
    return abs(width / height - target) <= target * tolerance


@functools.lru_cache(maxsize=1)
def _nd_aspect() -> tuple[float, float]:
    """The output aspect ratio and the tolerance an ND photo must meet."""
    from config import load_config
    cfg = load_config().get("images", {})
    return (cfg.get("medium_width", 480) / cfg.get("medium_height", 320),
            cfg.get("nd_aspect_tolerance", 0.02))


def taxon_photo_candidates(rec: dict) -> list[dict]:
    """An iNat record's default photo, then the taxon's other photos, in iNat's order."""
    default = {
        "url": rec.get("image_url") or "",
        "attribution": rec.get("image_attribution") or "",
        "license": rec.get("image_license") or "",
        "width": rec.get("image_width"),
        "height": rec.get("image_height"),
    }
    return [default] + [p for p in rec.get("taxon_photos") or [] if p["url"] != default["url"]]


def strip_html_tags(text: str) -> str:
    """Remove HTML tags from text."""
    return re.sub(r"<[^>]+>", "", text).strip()
