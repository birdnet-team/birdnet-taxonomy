#!/usr/bin/env python3
"""
FastAPI web server for browsing and querying species metadata.

Provides:
  - HTML pages: home/search, species detail
  - REST API: /api/species, /api/species/{name}, /api/search, /api/stats
  - Image proxy: /api/image/{scientific_name}?size=  (WebP, cached)
  - Auto-generated docs at /docs (Swagger)

Usage:
    python -m web.server                   # start on port 8000
    python -m web.server --port 3000       # custom port
    python -m web.server --dev             # load from dev/ instead of dist/
    uvicorn web.server:app --reload        # development with auto-reload
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import logging
import os
import re
import time
import unicodedata
from collections import Counter
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Query, Request as FRequest
from fastapi.openapi.docs import get_swagger_ui_html
from pydantic import BaseModel, Field, field_validator
from utils.images import ImageSize, save_species_image
from fastapi.responses import (
    FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response,
)
from fastapi.templating import Jinja2Templates

from config import (
    ROOT, LOCALE_NAMES, get_taxonomy_version, load_config,
    load_root_path, load_host_name, release_file, id_changes_file, get_models,
)

_taxonomy_version = get_taxonomy_version()
_models = get_models()  # read once, like the data: a config change needs a restart


# ---------------------------------------------------------------------------
# Pydantic response models (for OpenAPI schema + Swagger examples)
# ---------------------------------------------------------------------------

_SPECIES_EXAMPLE: dict[str, Any] = {
    "taxonomy_version": _taxonomy_version,
    "birdnet_id": "BN00483",
    "scientific_name": "Anas platyrhynchos",
    "common_name": "Mallard",
    "taxon_group": "Aves",
    "inat_id": 6930,
    "ebird_code": "mallar3",
    "ml_taxon_code": "mallar3",
    "xc_name": "Anas platyrhynchos",
    "gbif_id": 9761484,
    "ncbi_id": 8839,
    "avibase_id": "85625D75",
    "birdlife_id": 22680186,
    "wikidata_qid": "Q25348",
    "commonness": 100.0,
    "image": {
        "src": "https://static.inaturalist.org/photos/123/original.jpeg",
        "thumb": "https://birdnet.cornell.edu/taxonomy/api/image/Anas%20platyrhynchos?size=thumb",
        "medium": "https://birdnet.cornell.edu/taxonomy/api/image/Anas%20platyrhynchos?size=medium",
        "source": "iNaturalist",
        "author": "anonymous",
        "license": "cc-by-sa",
    },
    "avicommons_image": {
        "src": "https://static.avicommons.org/mallar3-442898452-900.jpg",
        "thumb": "https://static.avicommons.org/mallar3-442898452-160.jpg",
        "medium": "https://static.avicommons.org/mallar3-442898452-480.jpg",
        "author": "David H. Gleit",
        "license": "cc-by-nc-2.5",
    },
    "description_source": "wikipedia",
    "translate_locales": ["pt"],
    "descriptions": {
        "en": "This large, familiar duck inhabits diverse aquatic environments...",
        "de": "Diese große, bekannte Ente bewohnt vielfältige Gewässer...",
        "pt": "Este pato grande e familiar habita diversos ambientes aquáticos...",
    },
    "wikipedia_urls": {
        "en": "https://en.wikipedia.org/wiki/Mallard",
        "de": "https://de.wikipedia.org/wiki/Stockente",
    },
    "common_names": {
        "en": "Mallard",
        "de": "Stockente",
        "fr": "Canard colvert",
        "es": "Ánade azulón",
    },
}

_SPECIES_LIST_EXAMPLE: dict[str, Any] = {
    k: v for k, v in _SPECIES_EXAMPLE.items() if k != "taxonomy_version"
}


class SpeciesRecord(BaseModel):
    """Full species metadata record."""
    taxonomy_version: Optional[str] = Field(None, examples=[_taxonomy_version])
    birdnet_id: Optional[str] = Field(None, examples=["BN00483"])
    scientific_name: Optional[str] = Field(None, examples=["Anas platyrhynchos"])
    scientific_name_aliases: Optional[list[str]] = Field(
        None,
        description="Clean binomial scientific names that resolve to this canonical species",
        examples=[["Anas boschas"]],
    )
    common_name_aliases: Optional[list[str]] = Field(
        None,
        description="Additional common-name search aliases (sound classes, and reviewed species aliases such as 'human vocal' for Homo sapiens)",
        examples=[["chain saw", "power saw"]],
    )
    common_name: str = Field("", examples=["Mallard"])
    common_name_alt: Optional[str] = Field(None, description="Alternative English name (Clements/eBird)", examples=["Rock Pigeon"])
    taxon_group: str = Field("", examples=["Aves"])
    record_type: Optional[str] = Field("species", examples=["species", "sound_class"])
    inat_id: Optional[int] = Field(None, examples=[6930])
    ebird_code: Optional[str] = Field(None, examples=["mallar3"])
    ebird_code_aliases: Optional[list[str]] = Field(
        None,
        description="Codes of eBird species the record includes as aliases (AviList lumps them)",
        examples=[["purswa2", "purswa6"]],
    )
    split_from: Optional[str] = Field(
        None, description="Scientific name that covered the species before a reviewed split",
        examples=["Setophaga petechia"])
    split_from_checklist: Optional[str] = Field(
        None, description="Checklist edition that split the species", examples=["Clements v2025"])
    ml_taxon_code: Optional[str] = Field(None, examples=["mallar3"])
    xc_name: Optional[str] = Field(None, examples=["Anas platyrhynchos"])
    observationorg_id: Optional[int] = Field(None, description="observation.org species ID", examples=[198])
    gbif_id: Optional[int] = Field(None, examples=[9761484])
    ncbi_id: Optional[int] = Field(None, examples=[8839])
    avibase_id: Optional[str] = Field(None, examples=["85625D75"])
    birdlife_id: Optional[int] = Field(None, examples=[22680186])
    wikidata_qid: Optional[str] = Field(None, description="Wikidata item ID", examples=["Q25348"])
    commonness: Optional[float] = Field(
        None, description="How often the species is observed on iNaturalist, as a percentile (0-100) within its taxon group; not abundance",
        examples=[100.0])
    class_: Optional[str] = Field(None, alias="class", description="Taxonomic class; empty for sound classes", examples=["Aves"])
    order: Optional[str] = Field(None, description="Taxonomic order; empty for sound classes", examples=["Passeriformes"])
    family: Optional[str] = Field(None, description="Taxonomic family; empty for sound classes", examples=["Turdidae"])
    genus: Optional[str] = Field(None, description="Genus, the first word of the scientific name; empty for sound classes", examples=["Turdus"])
    audioset_id: Optional[str] = Field(None, description="AudioSet ontology ID (sound classes)", examples=["/m/09x0r"])
    audioset_path: Optional[list[str]] = Field(
        None, description="Sound classes: the class's path in the AudioSet ontology, top class first",
        examples=[["Sounds of things", "Vehicle", "Aircraft", "Helicopter"]])
    parent: Optional[str] = Field(None, description="Nearest broader sound class in the AudioSet hierarchy (sound classes)", examples=["Speech"])
    models: Optional[dict[str, dict]] = Field(
        None,
        description="Models trained on the record, by model name: in_model says whether the released "
                    "model has the class, training_hours how much training audio it had",
        examples=[{"BirdNET+ V3.0": {"in_model": True, "training_hours": 428.665}}],
    )
    low_resource: Optional[bool] = Field(
        None,
        description="true when the record has no real image or English description; image URLs then serve the dummy image",
        examples=[False])
    found: Optional[bool] = Field(
        None,
        description="false on the placeholder returned for an unknown name (fallback=true); absent on real records",
        examples=[False])

    @field_validator("birdlife_id", "gbif_id", "ncbi_id", "inat_id",
                     "observationorg_id", mode="before")
    @classmethod
    def _empty_str_to_none(cls, v):
        if v == "":
            return None
        return v
    image: Optional[dict[str, str]] = Field(
        None,
        description="Image proxy URLs and attribution",
        examples=[{
            "src": "https://static.inaturalist.org/photos/123/original.jpeg",
            "thumb": "https://birdnet.cornell.edu/taxonomy/api/image/Anas%20platyrhynchos?size=thumb",
            "medium": "https://birdnet.cornell.edu/taxonomy/api/image/Anas%20platyrhynchos?size=medium",
            "source": "iNaturalist",
            "author": "anonymous",
            "license": "cc-by-sa",
        }],
    )
    avicommons_image: Optional[dict[str, str]] = Field(
        None,
        description="Matching Avicommons bird photo (by eBird code), referenced alongside the species image; URLs point to static.avicommons.org",
        examples=[_SPECIES_EXAMPLE["avicommons_image"]],
    )
    description_source: Optional[str] = Field(None, examples=["wikipedia"])
    description_sources: Optional[dict[str, str]] = Field(
        None,
        description="Per-locale description source labels",
        examples=[{"en": "wikipedia", "de": "llm"}],
    )
    image_crop_anchor: Optional[int] = Field(
        None,
        description="Optional manual 3x3 crop anchor for the species image (1=top-left, 5=center, 9=bottom-right)",
        examples=[5],
    )
    translate_locales: Optional[list[str]] = Field(
        None,
        description="Locales whose description text is provided by the LLM translator rather than the base source",
        examples=[["pt"]],
    )
    descriptions: Optional[dict[str, str]] = Field(None, examples=[{"en": "A large, familiar duck...", "de": "Eine große, bekannte Ente..."}])
    wikipedia_urls: Optional[dict[str, str]] = Field(None, examples=[{"en": "https://en.wikipedia.org/wiki/Mallard", "de": "https://de.wikipedia.org/wiki/Stockente"}])
    common_names: Optional[dict[str, str]] = Field(None, examples=[{"en": "Mallard", "de": "Stockente", "fr": "Canard colvert"}])

    model_config = {"extra": "allow"}


class PaginatedSpecies(BaseModel):
    """Paginated list of species records."""
    taxonomy_version: str = Field(..., examples=[_taxonomy_version])
    total: int = Field(..., examples=[18093])
    page: int = Field(..., examples=[1])
    per_page: int = Field(..., examples=[50])
    results: list[dict[str, Any]] = Field(...)

    model_config = {
        "json_schema_extra": {
            "examples": [{
                "taxonomy_version": _taxonomy_version,
                "total": 18093,
                "page": 1,
                "per_page": 2,
                "results": [_SPECIES_LIST_EXAMPLE],
            }],
        },
    }


class SearchResponse(PaginatedSpecies):
    """Search results with query echo."""
    query: str = Field(..., examples=["mallard"])

    model_config = {
        "json_schema_extra": {
            "examples": [{
                "query": "mallard",
                "taxonomy_version": _taxonomy_version,
                "total": 1,
                "page": 1,
                "per_page": 50,
                "results": [_SPECIES_LIST_EXAMPLE],
            }],
        },
    }


class StatsResponse(BaseModel):
    """Dataset statistics."""
    taxonomy_version: str = Field(..., examples=[_taxonomy_version])
    total_species: int = Field(..., examples=[18093])
    groups: dict[str, int] = Field(..., examples=[{"Aves": 11022, "Insecta": 2842, "Amphibia": 2302, "Mammalia": 1369, "Reptilia": 215, "Actinopterygii": 155, "Anthropogenic": 56}])
    locales: list[str] = Field(..., examples=[["af", "ar", "bg", "de", "es", "fr", "ja", "ko", "zh"]])
    models: dict[str, dict] = Field(
        ..., description="Per model: its number of classes and their hours of training audio",
        examples=[{"BirdNET+ V3.0": {"classes": 11725, "training_hours": 58197.1}}])


class GroupCount(BaseModel):
    """Taxon group with species count."""
    name: str = Field(..., examples=["Aves"])
    count: int = Field(..., examples=[11022])

MAX_PER_PAGE = 500
MAX_QUERY_CHARS = 200

WEB_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = WEB_DIR / "templates"
STATIC_DIR = WEB_DIR / "static"


def _with_root_path(path: str) -> str:
    """Prefix a local path with the configured deployment root."""
    if not path.startswith("/"):
        path = f"/{path}"
    return f"{_root_path}{path}" if _root_path else path


def _with_image_prefix(path: str) -> str:
    """Prefix an image/API path with HOST_NAME and ROOT_PATH when available."""
    rooted = _with_root_path(path)
    return f"{_host_name}{rooted}" if _host_name else rooted


def _quote_path(value: Any) -> str:
    """Quote a path segment for safe inclusion in URLs."""
    return quote(str(value), safe="")


_root_path = load_root_path()
_host_name = load_host_name()
_site_title = "BirdNET+ Taxonomy"

# Browsers load from this site only, so no third party sees a visitor.
_CONTENT_SECURITY_POLICY = (
    "default-src 'self'; img-src 'self' data:; script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline'; object-src 'none'; base-uri 'self'; form-action 'self'"
)
_UNLOGGED_PATHS = ("/api/image/", "/static/", "/ping")

USER_AGENT = "BirdNET Species Data Bot (https://github.com/birdnet-team/birdnet-taxonomy)"

# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------

_species_list: list[dict] = []
_species_by_name: dict[str, dict] = {}
_species_by_common: dict[str, dict] = {}
_species_by_ebird: dict[str, dict] = {}
_species_by_ml_code: dict[str, dict] = {}
_species_by_xc: dict[str, dict] = {}
_species_by_birdnet: dict[str, dict] = {}
_species_by_inat_id: dict[int, dict] = {}
_species_by_alias: dict[str, dict] = {}
_search_index: list[tuple[str, str, str, set[str], dict]] = []
_all_locales: list[tuple[str, str]] = []  # (code, display_name) sorted


def _find_species(identifier: str) -> dict | None:
    """Resolve a species by scientific name, common name, eBird code, or iNat ID."""
    # Scientific name (exact, case-insensitive)
    rec = _species_by_name.get(identifier) or _species_by_name.get(identifier.lower())
    if rec:
        return rec
    # Scientific aliases (case-insensitive)
    rec = _species_by_alias.get(identifier.lower())
    if rec:
        return rec
    # BirdNET ID (case-insensitive)
    rec = _species_by_birdnet.get(identifier.upper())
    if rec:
        return rec
    # eBird code (case-insensitive)
    rec = _species_by_ebird.get(identifier.lower())
    if rec:
        return rec
    # ML taxon code (case-insensitive)
    rec = _species_by_ml_code.get(identifier.lower())
    if rec:
        return rec
    # XC scientific name (case-insensitive)
    rec = _species_by_xc.get(identifier.lower())
    if rec:
        return rec
    # Common name (case-insensitive), after the codes: a name in a small
    # locale can equal another species' code.
    rec = _species_by_common.get(identifier.lower())
    if rec:
        return rec
    # iNat taxon ID (numeric string)
    try:
        rec = _species_by_inat_id.get(int(identifier))
        if rec:
            return rec
    except (ValueError, TypeError):
        pass
    return None


def load_data(dev: bool = False):
    """Load the release JSON into memory."""
    global _species_list, _species_by_name, _species_by_common
    global _species_by_ebird, _species_by_ml_code, _species_by_xc, _species_by_birdnet, _species_by_inat_id, _species_by_alias
    global _search_index, _all_locales

    for d in (["dev", "dist"] if dev else ["dist", "dev"]):
        path = release_file(ROOT / d, "json")
        if path.exists():
            with open(path, encoding="utf-8") as f:
                _species_list = json.load(f)
            print(f"Loaded {len(_species_list)} species from {path}")
            break
    else:
        print(f"WARNING: No {release_file(ROOT, 'json').name} found. "
              "Run: python -m build.metadata")
        _species_list = []

    _species_by_name = {}
    _species_by_common = {}
    _species_by_ebird = {}
    _species_by_ml_code = {}
    _species_by_xc = {}
    _species_by_birdnet = {}
    _species_by_inat_id = {}
    _species_by_alias = {}
    _search_index = []

    locale_set: set[str] = set()

    for rec in _species_list:
        sci = rec.get("scientific_name", "")
        common = rec.get("common_name", "")
        if sci:
            _species_by_name[sci] = rec
            _species_by_name[sci.lower()] = rec
        if common:
            _species_by_common[common.lower()] = rec
        for name in rec.get("common_names", {}).values():
            if name:
                _species_by_common.setdefault(name.lower(), rec)
        ebird_code = rec.get("ebird_code", "")
        if ebird_code:
            _species_by_ebird[ebird_code.lower()] = rec
        for code in rec.get("ebird_code_aliases", []):
            _species_by_ebird.setdefault(code.lower(), rec)
        bn_id = rec.get("birdnet_id", "")
        if bn_id:
            _species_by_birdnet[bn_id.upper()] = rec
        ml_code = rec.get("ml_taxon_code", "")
        if ml_code and ml_code != ebird_code:
            _species_by_ml_code[ml_code.lower()] = rec
        xc_name = rec.get("xc_name", "")
        if xc_name and xc_name != sci:
            _species_by_xc[xc_name.lower()] = rec
        inat_id = rec.get("inat_id")
        if inat_id:
            _species_by_inat_id[int(inat_id)] = rec
        common_alt = rec.get("common_name_alt", "")
        common_lower = _normalise(common)
        search_text = _normalise(f"{sci} {common} {common_alt}")
        alias_norms: set[str] = set()
        for alias in rec.get("scientific_name_aliases", []):
            if alias and alias != sci:
                _species_by_alias.setdefault(alias.lower(), rec)
                alias_norm = _normalise(alias)
                alias_norms.add(alias_norm)
                search_text += " " + alias_norm
        for alias in rec.get("common_name_aliases", []):
            if alias:
                _species_by_common.setdefault(alias.lower(), rec)
                alias_norm = _normalise(alias)
                alias_norms.add(alias_norm)
                search_text += " " + alias_norm
        for name in rec.get("common_names", {}).values():
            search_text += " " + _normalise(name)
        _search_index.append((sci.lower(), common_lower, search_text, alias_norms, rec))
        locale_set.update(rec.get("common_names", {}).keys())

    locale_set.discard("en")
    _all_locales = sorted(
        [(code, LOCALE_NAMES.get(code, code)) for code in locale_set],
        key=lambda x: x[1],
    )
    _refresh_field_set()
    print(f"  {len(_all_locales)} locales discovered from data")


def _normalise(text: str) -> str:
    """Normalise text for search: lowercase, strip accents."""
    text = text.lower()
    text = unicodedata.normalize("NFD", text)
    text = "".join(c for c in text if unicodedata.category(c) != "Mn")
    return text


# ---------------------------------------------------------------------------
# Image proxy helpers
# ---------------------------------------------------------------------------

_image_base: Path = ROOT / "dist" / "images"
_image_sizes: dict[str, ImageSize] = {}
_image_qualities: dict[str, int] = {}
_dev_mode: bool = False


def _init_image_config(dev: bool = False):
    """Load image proxy settings from config."""
    global _image_base, _image_sizes, _image_qualities, _dev_mode
    _dev_mode = dev
    cfg = load_config()
    img = cfg.get("images", {})
    _image_base = ROOT / ("dev" if dev else "dist") / "images"
    _image_base.mkdir(parents=True, exist_ok=True)
    _image_sizes = {
        "thumb": ImageSize(img.get("thumb_width", 150), img.get("thumb_height", 100)),
        "medium": ImageSize(img.get("medium_width", 480), img.get("medium_height", 320)),
    }
    _image_qualities = {
        "thumb": img.get("thumb_quality", 20),
        "medium": img.get("medium_quality", 60),
    }


# ---------------------------------------------------------------------------
# FastAPI app
# ---------------------------------------------------------------------------

class _NoWebSocketLog(logging.Filter):
    """Drop uvicorn's lines on WebSocket upgrades, which name the client.
    `python -m web.server` switches WebSocket off; plain `uvicorn` may not."""

    def filter(self, record: logging.LogRecord) -> bool:
        return "WebSocket" not in str(record.msg)


_websocket_log_filter = _NoWebSocketLog()


@asynccontextmanager
async def lifespan(application: FastAPI):
    # uvicorn imports this module afresh, so --dev arrives via the environment.
    dev = os.environ.get("SPECIES_DATA_DEV") == "1"
    if not _species_list:
        load_data(dev=dev)
    _init_image_config(dev=dev)
    templates.env.globals["quote_path"] = _quote_path
    # uvicorn's access log prints client addresses; privacy_middleware replaces it.
    logging.getLogger("uvicorn.access").disabled = True
    logging.getLogger("uvicorn.error").addFilter(_websocket_log_filter)
    yield


app = FastAPI(
    title=f"BirdNET+ Taxonomy API {_taxonomy_version}".strip(),
    description=(
        "Browse and query species metadata for BirdNET models.\n\n"
        "[Privacy](https://birdnet.cornell.edu/privacy/) · "
        "[Legal notice](https://birdnet.cornell.edu/legal/)"
    ),
    version="1.0.0",
    lifespan=lifespan,
    root_path=_root_path,
    docs_url=None,
    redoc_url=None,
    openapi_url="/openapi.json",
)

templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


@app.middleware("http")
async def privacy_middleware(request: FRequest, call_next):
    """Keep browsers on this site, and print a request line to the console.

    The line goes to stdout only and leaves out everything about the visitor:
    no address, user agent, or query string. Image, static, and uptime check
    requests appear only when they fail.
    """
    started = time.perf_counter()
    response = await call_next(request)
    response.headers["Content-Security-Policy"] = _CONTENT_SECURITY_POLICY
    response.headers["Referrer-Policy"] = "same-origin"
    path = request.scope["path"]
    if response.status_code >= 400 or not path.startswith(_UNLOGGED_PATHS):
        elapsed = (time.perf_counter() - started) * 1000
        print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {response.status_code} {request.method} "
              f"{quote(path, safe='/ ')[:200]} ({elapsed:.0f} ms)", flush=True)
    return response


@app.middleware("http")
async def normalize_root_path(request: FRequest, call_next):
    """Support proxies that either strip or preserve the configured prefix."""
    if _root_path:
        path = request.scope.get("path", "")
        prefix = _root_path
        if path == prefix or path.startswith(f"{prefix}/"):
            request.scope["root_path"] = prefix
            stripped = path[len(prefix):] or "/"
            request.scope["path"] = stripped
            raw_path = request.scope.get("raw_path")
            if raw_path:
                prefix_bytes = prefix.encode("utf-8")
                if raw_path == prefix_bytes or raw_path.startswith(prefix_bytes + b"/"):
                    request.scope["raw_path"] = raw_path[len(prefix_bytes):] or b"/"
    return await call_next(request)


@app.exception_handler(Exception)
async def server_error(request: FRequest, exc: Exception):
    """Unhandled errors bypass the middleware, so this response sets its own headers."""
    return PlainTextResponse("Internal Server Error", status_code=500, headers={
        "Content-Security-Policy": _CONTENT_SECURITY_POLICY,
        "Referrer-Policy": "same-origin",
    })


def _template_context(request: FRequest, **context: Any) -> dict[str, Any]:
    """Inject common template values that must respect the deployment prefix."""
    return {
        "request": request,
        "base": request.scope.get("root_path") or _root_path,
        "taxonomy_version": _taxonomy_version,
        "site_title": _site_title,
        **context,
    }


# ---------------------------------------------------------------------------
# Static files
# ---------------------------------------------------------------------------

@app.get("/static/{file_path:path}", include_in_schema=False)
async def static_file(file_path: str):
    """Serve static files."""
    safe = Path(file_path).name
    local = STATIC_DIR / safe
    if not local.exists() or not local.is_file():
        raise HTTPException(404, "Not found")
    suffix = local.suffix.lower()
    media = {
        ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
        ".svg": "image/svg+xml", ".ico": "image/x-icon",
        ".css": "text/css", ".js": "application/javascript",
        ".webp": "image/webp",
    }.get(suffix, "application/octet-stream")
    return Response(
        content=local.read_bytes(),
        media_type=media,
        headers={"Cache-Control": "public, max-age=86400"},
    )


# ---------------------------------------------------------------------------
# Image proxy endpoint
# ---------------------------------------------------------------------------


def _source_image_url(rec: dict) -> str:
    """Return the upstream source image URL from either metadata shape."""
    image = rec.get("image")
    if isinstance(image, dict):
        src = image.get("src", "")
        if src:
            return src
    return rec.get("image_url", "")

@app.get("/api/image/{scientific_name:path}",
         tags=["Images"],
         responses={200: {"content": {"image/webp": {}}}})
def image_proxy(scientific_name: str,
                size: str = Query("medium", description="Image size: thumb or medium")):
    """Serve a species image as WebP.

    A plain def: FastAPI runs it in a thread, so a slow image source does not
    block other requests.

    Sizes: thumb (150x100), medium (480x320).  Default is medium.
    Images are fetched from the original source, smart-cropped with YOLO,
    and saved to disk with meaningful filenames.  Subsequent requests are
    served directly from the saved file.
    """
    if size not in _image_sizes:
        raise HTTPException(400, f"Invalid size '{size}'. Use: thumb, medium")

    rec = _find_species(scientific_name)
    if not rec:
        # Unknown species — serve dummy fallback
        dummy = _image_base / size / "dummy.webp"
        if dummy.exists():
            return Response(
                content=dummy.read_bytes(),
                media_type="image/webp",
                headers={"Cache-Control": "public, max-age=86400"},
            )
        raise HTTPException(404, "Species not found")

    source_url = _source_image_url(rec)
    if not source_url:
        # Serve dummy fallback image
        dummy = _image_base / size / "dummy.webp"
        if dummy.exists():
            return Response(
                content=dummy.read_bytes(),
                media_type="image/webp",
                headers={"Cache-Control": "public, max-age=86400"},
            )
        raise HTTPException(404, "No image available for this species")

    sci = rec.get("scientific_name", "")
    common = rec.get("common_name", "")
    author = rec.get("image_author", "")
    crop_anchor = rec.get("image_crop_anchor")

    # Not on disk — fetch, crop, save with proper name
    image_dir = _image_base / size
    saved = save_species_image(
        url=source_url,
        scientific_name=sci,
        common_name=common,
        author=author,
        size=_image_sizes[size],
        image_dir=image_dir,
        quality=_image_qualities.get(size, 60),
        crop_anchor=crop_anchor,
    )
    if saved and saved.exists():
        return Response(
            content=saved.read_bytes(),
            media_type="image/webp",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    # Serve dummy fallback image, briefly: the failure may be temporary
    dummy = _image_base / size / "dummy.webp"
    if dummy.exists():
        return Response(
            content=dummy.read_bytes(),
            media_type="image/webp",
            headers={"Cache-Control": "public, max-age=300"},
        )

    raise HTTPException(502, "Failed to fetch or convert source image")


# ---------------------------------------------------------------------------
# HTML pages
# ---------------------------------------------------------------------------

@app.get("/", response_class=HTMLResponse, include_in_schema=False)
async def home(request: FRequest, q: str = "", group: str = "",
               lang: str = "", sort: str = "", model: str = "", hours: str = "",
               order: str = "", family: str = "", genus: str = "",
               page: int = 1, per_page: int = 51):
    """Home page with search and species listing.

    Without a chosen sort, browsing shows the most common species first and a
    search keeps its best-match order.
    """
    page = max(1, page)
    per_page = min(max(1, per_page), MAX_PER_PAGE)
    results = _search(q, group)

    results = _filter_species(results, order=order, family=family, genus=genus)

    # `model` is a model key: only the classes of that model. An unknown key
    # filters nothing, and hours then refer to the first model.
    models = _models
    if _model_name(model) and model:
        results = [r for r in results
                   if (r.get("models") or {}).get(_model_name(model), {}).get("in_model")]
    else:
        model = ""
    model_name = _model_name(model)
    low, high = HOURS_RANGES.get(hours, (None, None))
    if low is not None:
        results = [r for r in results
                   if (h := _training_hours(r, model_name)) is not None and low <= h < high]

    def _name_sort_key(r):
        name = r.get("common_name") or r.get("scientific_name", "")
        if lang:
            name = (r.get("common_names") or {}).get(lang) or name
        return name.lower()

    if sort == "a-z":
        results = sorted(results, key=_name_sort_key)
    elif sort == "z-a":
        results = sorted(results, key=_name_sort_key, reverse=True)
    elif sort == "common" or not (sort or q):
        results = sorted(results, key=lambda r: r.get("commonness") or 0, reverse=True)
    elif sort == "bn":
        results = sorted(results, key=lambda r: r.get("birdnet_id") or "")
    elif sort in ("hours", "hours-asc"):
        results = _sort_species(results, "-training_hours" if sort == "hours" else "training_hours",
                                model_name)

    total = len(results)
    total_hours = sum(_training_hours(r, model_name) or 0 for r in results)
    start = (page - 1) * per_page
    end = start + per_page
    page_results = results[start:end]
    total_pages = max(1, (total + per_page - 1) // per_page)

    groups = sorted(set(r.get("taxon_group", "") for r in _species_list if r.get("taxon_group")))

    return templates.TemplateResponse(request, "home.html", _template_context(
        request,
        species=page_results,
        query=q,
        group=group,
        lang=lang,
        sort=sort,
        model=model,
        hours=hours,
        ranks={"order": order, "family": family, "genus": genus},
        models=models,
        model_name=model_name,
        total_hours=total_hours,
        locales=_all_locales,
        groups=groups,
        total=total,
        page=page,
        per_page=per_page,
        total_pages=total_pages,
    ))


def _format_size(path: Path) -> str:
    """Human-readable file size."""
    try:
        size = path.stat().st_size
    except OSError:
        return ""
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024:
            return f"{size:.1f} {unit}" if unit != "B" else f"{size} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


@app.get("/download", response_class=HTMLResponse, include_in_schema=False)
async def download_page(request: FRequest):
    """Download page."""
    dd = _data_dir()
    locale_count = len(_all_locales)
    return templates.TemplateResponse(request, "download.html", _template_context(
        request,
        total_species=len(_species_list),
        locale_count=locale_count,
        csv_size=_format_size(release_file(dd, "csv")),
        json_size=_format_size(release_file(dd, "json")),
        zip_size=_format_size(release_file(dd, "zip")),
    ))


@app.get("/about", response_class=HTMLResponse, include_in_schema=False)
async def about_page(request: FRequest):
    """About page."""
    return templates.TemplateResponse(request, "about.html", _template_context(request))


@app.get("/docs", response_class=HTMLResponse, include_in_schema=False)
async def api_docs(request: FRequest):
    """Swagger UI from our own static files, with its online validator off."""
    base = request.scope.get("root_path") or _root_path
    return get_swagger_ui_html(
        openapi_url=f"{base}{app.openapi_url}",
        title=app.title,
        swagger_js_url=f"{base}/static/swagger-ui-bundle.js",
        swagger_css_url=f"{base}/static/swagger-ui.css",
        swagger_favicon_url=f"{base}/static/logo.png",
        swagger_ui_parameters={"validatorUrl": None},
    )


@app.get("/species/{scientific_name:path}", response_class=HTMLResponse,
         include_in_schema=False)
async def species_page(request: FRequest, scientific_name: str, lang: str = ""):
    """Species detail page. Accepts scientific name, common name, eBird code, or iNat ID.

    An unknown name renders the placeholder record (dummy image, a not-found
    note with a search link) instead of a 404, like the API.
    """
    rec = _find_species(scientific_name)
    if not rec:
        rec = {**_placeholder_record(scientific_name), "commonness": None}

    # Redirect to canonical URL if accessed via alias
    canonical = rec.get("scientific_name", "")
    if canonical and scientific_name != canonical:
        redirect_url = _with_root_path(f"/species/{_quote_path(canonical)}")
        if lang:
            redirect_url += f"?lang={lang}"
        return RedirectResponse(url=redirect_url, status_code=302)

    lang_name = dict(_all_locales).get(lang, lang) if lang else ""
    return templates.TemplateResponse(request, "species.html", _template_context(
        request,
        s=rec,
        lang=lang,
        lang_name=lang_name,
    ))


# ---------------------------------------------------------------------------
# REST API — projection, filtering, sorting helpers
# ---------------------------------------------------------------------------

# All top-level keys that exist in species records
_ALL_FIELDS: set[str] = set()


def _refresh_field_set():
    """Rebuild the set of known top-level fields from loaded data.

    Reports API field names (``image`` instead of the internal
    ``image_url`` / ``image_source`` / ``image_author`` / ``image_license``).
    """
    global _ALL_FIELDS
    fields: set[str] = set()
    for rec in _species_list:
        fields.update(rec.keys())
    # Replace internal image_* keys with the API-facing 'image' key
    for k in ("image_url", "image_source", "image_author", "image_license"):
        fields.discard(k)
    fields.discard("image_url_cropped")
    fields.add("image")
    _ALL_FIELDS = fields


def _api_record(record: dict) -> dict:
    """Transform a raw data record for API output.

    Normalizes image data into a single ``image`` dict containing source and
    proxy URLs plus attribution metadata.
    """
    rec = dict(record)  # shallow copy

    sci = rec.get("scientific_name", "")
    image = rec.get("image")
    url = rec.pop("image_url", None)
    source = rec.pop("image_source", None)
    author = rec.pop("image_author", None)
    lic = rec.pop("image_license", None)
    rec.pop("image_url_cropped", None)

    if isinstance(image, dict):
        img = dict(image)
    elif url and sci:
        img = {
            "src": url,
            "thumb": _with_image_prefix(f"/api/image/{_quote_path(sci)}?size=thumb"),
            "medium": _with_image_prefix(f"/api/image/{_quote_path(sci)}?size=medium"),
        }
    else:
        img = None

    if img:
        if source:
            img["source"] = source
        if author:
            img["author"] = author
        if lic:
            img["license"] = lic
        rec["image"] = img
    else:
        rec["image"] = None

    return rec


def _project(record: dict, fields: str | None, exclude: str | None,
             locale: str | None) -> dict:
    """Apply field selection / exclusion and locale filtering to a record.

    ``fields`` and ``exclude`` are comma-separated top-level key names.
    ``locale`` is a comma-separated list of locale codes.  When given,
    ``common_names`` and ``descriptions`` are trimmed to only those locales.
    """
    rec = _api_record(record)

    # --- locale filter ---
    if locale:
        codes = {c.strip() for c in locale.split(",") if c.strip()}
        if codes:
            if "common_names" in rec and isinstance(rec["common_names"], dict):
                rec["common_names"] = {
                    k: v for k, v in rec["common_names"].items() if k in codes
                }
            if "descriptions" in rec and isinstance(rec["descriptions"], dict):
                rec["descriptions"] = {
                    k: v for k, v in rec["descriptions"].items() if k in codes
                }
            if "wikipedia_urls" in rec and isinstance(rec["wikipedia_urls"], dict):
                rec["wikipedia_urls"] = {
                    k: v for k, v in rec["wikipedia_urls"].items() if k in codes
                }

    # --- field inclusion ---
    if fields:
        keys = {f.strip() for f in fields.split(",") if f.strip()}
        rec = {k: v for k, v in rec.items() if k in keys}

    # --- field exclusion ---
    elif exclude:
        keys = {f.strip() for f in exclude.split(",") if f.strip()}
        for k in keys:
            rec.pop(k, None)

    return rec


# Home page filter: training audio in hours, lower bound included.
HOURS_RANGES = {
    "0-1": (0, 1), "1-10": (1, 10), "10-100": (10, 100), "100-": (100, float("inf")),
}


def _model_name(model: str = "") -> str:
    """Name of the model given by name or key; the first configured model by default."""
    for m in _models:
        if model.lower() in (m["name"].lower(), m["key"].lower()):
            return m["name"]
    return _models[0]["name"] if _models and not model else ""


def _training_hours(rec: dict, model_name: str) -> float | None:
    """Hours of training audio the model had for the record, or None."""
    entry = (rec.get("models") or {}).get(model_name)
    return entry["training_hours"] if entry else None


def _filter_species(data: list[dict], *,
                    group: str = "",
                    has_image: str = "",
                    has_description: str = "",
                    description_source: str = "",
                    model: str = "",
                    order: str = "",
                    family: str = "",
                    genus: str = "",
                    min_training_hours: float | None = None,
                    max_training_hours: float | None = None,
                    min_commonness: float | None = None,
                    max_commonness: float | None = None) -> list[dict]:
    """Apply boolean / range filters to a species list."""
    result = data

    if group:
        result = [r for r in result
                  if r.get("taxon_group", "").lower() == group.lower()]

    if has_image:
        want = has_image.lower() in ("true", "1", "yes")
        result = [r for r in result if bool((r.get("image") or {}).get("src") or r.get("image_url")) == want]

    if has_description:
        want = has_description.lower() in ("true", "1", "yes")
        result = [r for r in result
                  if bool((r.get("descriptions") or {}).get("en")) == want]

    if description_source:
        sources = {s.strip().lower() for s in description_source.split(",") if s.strip()}
        result = [r for r in result
                  if (r.get("description_source") or "").lower() in sources]

    for rank, value in (("order", order), ("family", family), ("genus", genus)):
        if value:
            result = [r for r in result if (r.get(rank) or "").lower() == value.lower()]

    model_name = _model_name(model)
    if model and not model_name:
        raise HTTPException(400, f"Unknown model '{model}'. Use: "
                                 f"{', '.join(m['key'] for m in _models)}")
    if model:
        result = [r for r in result
                  if (r.get("models") or {}).get(model_name, {}).get("in_model")]

    if min_training_hours is not None:
        result = [r for r in result if (_training_hours(r, model_name) or 0) >= min_training_hours]

    if max_training_hours is not None:
        result = [r for r in result
                  if (h := _training_hours(r, model_name)) is not None and h <= max_training_hours]

    if min_commonness is not None:
        result = [r for r in result
                  if r.get("commonness") is not None and r["commonness"] >= min_commonness]

    if max_commonness is not None:
        result = [r for r in result
                  if r.get("commonness") is not None and r["commonness"] <= max_commonness]

    return result


def _sort_species(data: list[dict], sort: str, model_name: str = "") -> list[dict]:
    """Sort species list by field name.  Prefix with ``-`` for descending.

    ``training_hours`` sorts by the hours in ``model_name``, by default the first model."""
    if not sort:
        return data
    desc = sort.startswith("-")
    key = sort.lstrip("-").strip()
    if not key:
        return data

    def sort_key(r: dict):
        v = r.get(key)
        if isinstance(v, (int, float)):
            return (0, v)
        return (0, str(v).lower())

    if key == "training_hours":
        name = model_name or _model_name()
        present = [r for r in data if _training_hours(r, name) is not None]
        return (sorted(present, key=lambda r: _training_hours(r, name), reverse=desc)
                + [r for r in data if _training_hours(r, name) is None])

    # Records without a value go last in either direction.
    present = [r for r in data if r.get(key) is not None]
    return sorted(present, key=sort_key, reverse=desc) + [r for r in data if r.get(key) is None]


def _to_csv(records: list[dict], fields: str | None = None) -> str:
    """Convert list of records to CSV string.

    Nested dicts are JSON-encoded in cells, except description excerpts,
    which are omitted from CSV exports.
    """
    if not records:
        return ""

    blocked = {"descriptions", "description"}

    if fields:
        columns = [f.strip() for f in fields.split(",") if f.strip() and f.strip() not in blocked]
    else:
        # Deterministic column order: fixed columns first, rest sorted
        priority = [
            "scientific_name", "common_name", "taxon_group",
            "inat_id", "ebird_code",
        ]
        all_keys: set[str] = set()
        for r in records:
            all_keys.update(r.keys())
        all_keys -= blocked
        columns = [c for c in priority if c in all_keys]
        columns += sorted(all_keys - set(columns))

    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=columns, extrasaction="ignore")
    writer.writeheader()
    for rec in records:
        row = {}
        for c in columns:
            v = rec.get(c)
            if isinstance(v, dict):
                row[c] = json.dumps(v, ensure_ascii=False)
            elif v is None:
                row[c] = ""
            else:
                row[c] = v
        writer.writerow(row)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# REST API
# ---------------------------------------------------------------------------

@app.get("/ping", tags=["API"], responses={503: {"description": "No metadata loaded"}})
@app.head("/ping", include_in_schema=False)
async def ping():
    """Uptime check: 200 while the server holds its data, 503 when it holds none."""
    return JSONResponse(
        {"status": "ok" if _species_list else "no data", "taxonomy_version": _taxonomy_version},
        status_code=200 if _species_list else 503,
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/stats", tags=["API"], response_model=StatsResponse)
async def api_stats():
    """Pipeline statistics: total species, counts per taxon group."""
    groups = Counter(r.get("taxon_group", "unknown") for r in _species_list)
    return {
        "taxonomy_version": _taxonomy_version,
        "total_species": len(_species_list),
        "groups": dict(sorted(groups.items())),
        "locales": [code for code, _ in _all_locales],
        "models": {
            m["name"]: {
                "classes": len(entries := [e for r in _species_list
                                           if (e := (r.get("models") or {}).get(m["name"])) and e["in_model"]]),
                "training_hours": round(sum(e["training_hours"] for e in entries), 1),
            }
            for m in _models
        },
    }


@app.get("/api/groups", tags=["API"], response_model=list[GroupCount])
async def api_groups():
    """List available taxon groups with species counts."""
    groups = Counter(r.get("taxon_group", "unknown") for r in _species_list)
    return [{"name": g, "count": c} for g, c in sorted(groups.items())]


@app.get("/api/locales", tags=["API"],
         summary="List available locale codes")
async def api_locales():
    """List all locale codes present in the dataset with their display names."""
    return [{"code": code, "name": name} for code, name in _all_locales]


@app.get("/api/fields", tags=["API"], response_model=list[str])
async def api_fields():
    """List all available top-level field names in species records.

    Returns the names of every top-level key that appears in at least one
    species record.  Use these names with the `fields` and `exclude`
    query parameters on other endpoints.
    """
    return sorted(_ALL_FIELDS)


@app.get("/api/search", tags=["API"],
         response_model=SearchResponse,
         response_model_exclude_none=True)
async def api_search(
    q: str = Query("", description="Search query (scientific or common name)"),
    group: str = Query("", description="Filter by taxon group"),
    has_image: str = Query("", description="Filter: true/false"),
    has_description: str = Query("", description="Filter: true/false"),
    description_source: str = Query("", description="Filter by source (wikipedia, audioset, llm, llm_fallback)"),
    model: str = Query("", description="Only classes of this model, by name or key (e.g. birdnet_v3.0)"),
    order: str = Query("", description="Filter by taxonomic order (e.g. Passeriformes)"),
    family: str = Query("", description="Filter by taxonomic family (e.g. Turdidae)"),
    genus: str = Query("", description="Filter by genus (e.g. Turdus)"),
    min_training_hours: Optional[float] = Query(None, ge=0, description="Minimum hours of training audio in the model (default: the first model)"),
    max_training_hours: Optional[float] = Query(None, ge=0, description="Maximum hours of training audio; records without training audio are left out"),
    min_commonness: Optional[float] = Query(None, ge=0, le=100, description="Minimum commonness (0-100)"),
    max_commonness: Optional[float] = Query(None, ge=0, le=100, description="Maximum commonness (0-100)"),
    sort: str = Query("", description="Sort field (prefix '-' for desc, e.g. -commonness)"),
    fields: Optional[str] = Query(None, description="Comma-separated fields to include"),
    exclude: Optional[str] = Query(None, description="Comma-separated fields to exclude"),
    locale: Optional[str] = Query(None, description="Comma-separated locale codes for common_names/descriptions"),
    format: str = Query("json", description="Response format: json or csv"),
    page: int = Query(1, ge=1, description="Page number"),
    per_page: int = Query(50, ge=1, le=MAX_PER_PAGE, description="Results per page"),
):
    """Search species by name with full filtering, sorting, and field selection."""
    results = _search(q, group)
    results = _filter_species(
        results, group=group,
        has_image=has_image, has_description=has_description,
        description_source=description_source, model=model,
        order=order, family=family, genus=genus,
        min_training_hours=min_training_hours, max_training_hours=max_training_hours,
        min_commonness=min_commonness, max_commonness=max_commonness,
    )
    results = _sort_species(results, sort, _model_name(model))

    total = len(results)
    start = (page - 1) * per_page
    page_results = results[start:start + per_page]
    page_results = [_project(r, fields, exclude, locale) for r in page_results]

    if format == "csv":
        return Response(
            content=_to_csv(page_results, fields),
            media_type="text/csv",
            headers={"Content-Disposition": "attachment; filename=search_results.csv"},
        )

    return {
        "taxonomy_version": _taxonomy_version,
        "query": q,
        "total": total,
        "page": page,
        "per_page": per_page,
        "results": page_results,
    }


@app.get("/api/suggest", tags=["API"],
         summary="Autocomplete suggestions for species search")
async def api_suggest(
    q: str = Query("", description="Search prefix"),
    limit: int = Query(8, ge=1, le=20, description="Max suggestions"),
    lang: str = Query("", description="Locale code for localized common names (e.g. de, fr)"),
):
    """Return lightweight suggestions for search-as-you-type."""
    if len(q) < 2:
        return []
    results = _search(q, "")
    suggestions = []
    for rec in results[:limit]:
        common_name = rec.get("common_name", "")
        if lang:
            common_name = (rec.get("common_names") or {}).get(lang) or common_name
        suggestions.append({
            "scientific_name": rec.get("scientific_name", ""),
            "common_name": common_name,
        })
    return suggestions


@app.get("/api/species", tags=["API"],
         response_model=PaginatedSpecies,
         response_model_exclude_none=True)
async def api_species_list(
    q: str = Query("", description="Search query (scientific or common name)"),
    group: str = Query("", description="Filter by taxon group"),
    has_image: str = Query("", description="Filter: true/false"),
    has_description: str = Query("", description="Filter: true/false"),
    description_source: str = Query("", description="Filter by source (wikipedia, audioset, llm, llm_fallback)"),
    model: str = Query("", description="Only classes of this model, by name or key (e.g. birdnet_v3.0)"),
    order: str = Query("", description="Filter by taxonomic order (e.g. Passeriformes)"),
    family: str = Query("", description="Filter by taxonomic family (e.g. Turdidae)"),
    genus: str = Query("", description="Filter by genus (e.g. Turdus)"),
    min_training_hours: Optional[float] = Query(None, ge=0, description="Minimum hours of training audio in the model (default: the first model)"),
    max_training_hours: Optional[float] = Query(None, ge=0, description="Maximum hours of training audio; records without training audio are left out"),
    min_commonness: Optional[float] = Query(None, ge=0, le=100, description="Minimum commonness (0-100)"),
    max_commonness: Optional[float] = Query(None, ge=0, le=100, description="Maximum commonness (0-100)"),
    sort: str = Query("", description="Sort field (prefix '-' for desc, e.g. -commonness)"),
    fields: Optional[str] = Query(None, description="Comma-separated fields to include"),
    exclude: Optional[str] = Query(None, description="Comma-separated fields to exclude"),
    locale: Optional[str] = Query(None, description="Comma-separated locale codes for common_names/descriptions"),
    format: str = Query("json", description="Response format: json or csv"),
    page: int = Query(1, ge=1, description="Page number"),
    per_page: int = Query(50, ge=1, le=MAX_PER_PAGE, description="Results per page"),
):
    """List all species with filtering, sorting, field selection, and pagination."""
    base_list = _search(q, group) if q else _species_list
    data = _filter_species(
        base_list, group=group,
        has_image=has_image, has_description=has_description,
        description_source=description_source, model=model,
        order=order, family=family, genus=genus,
        min_training_hours=min_training_hours, max_training_hours=max_training_hours,
        min_commonness=min_commonness, max_commonness=max_commonness,
    )
    data = _sort_species(data, sort, _model_name(model))

    total = len(data)
    start = (page - 1) * per_page
    page_results = data[start:start + per_page]
    page_results = [_project(r, fields, exclude, locale) for r in page_results]

    if format == "csv":
        return Response(
            content=_to_csv(page_results, fields),
            media_type="text/csv",
            headers={"Content-Disposition": "attachment; filename=species.csv"},
        )

    return {
        "taxonomy_version": _taxonomy_version,
        "total": total,
        "page": page,
        "per_page": per_page,
        "results": page_results,
    }


def _placeholder_record(name: str) -> dict:
    """Stand-in for an unknown name, so clients can still render something:
    the requested name, no metadata, and the dummy image (the image proxy
    serves it for unknown names)."""
    quoted = _quote_path(name)
    return {
        "found": False,
        "scientific_name": name,
        "common_name": name,
        "taxon_group": "",
        "record_type": "unknown",
        "common_names": {},
        "descriptions": {},
        "image": {
            "thumb": _with_image_prefix(f"/api/image/{quoted}?size=thumb"),
            "medium": _with_image_prefix(f"/api/image/{quoted}?size=medium"),
        },
    }


@app.get("/api/species/{scientific_name:path}", tags=["API"],
         response_model=SpeciesRecord,
         response_model_exclude_none=True,
         response_model_exclude_unset=True,
         responses={404: {"description": "Unknown name and fallback=false"}})
async def api_species_detail(
    scientific_name: str,
    fields: Optional[str] = Query(None, description="Comma-separated fields to include"),
    exclude: Optional[str] = Query(None, description="Comma-separated fields to exclude"),
    locale: Optional[str] = Query(None, description="Comma-separated locale codes for common_names/descriptions"),
    fallback: bool = Query(True, description="For an unknown name, return a placeholder record "
                                             "(found=false, dummy image) instead of a 404"),
):
    """Get full metadata for one species by scientific name, common name, eBird code, or iNat ID.

    An unknown name returns a placeholder record (`found: false`, the
    requested name as scientific and common name, dummy image URLs) so
    clients can render it without failing; pass `fallback=false` for a 404.
    """
    rec = _find_species(scientific_name)
    if not rec:
        if not fallback:
            raise HTTPException(status_code=404, detail="Species not found")
        rec = _placeholder_record(scientific_name)
    out = _project(rec, fields, exclude, locale)
    if rec.get("found") is False:
        out["found"] = False  # kept through field selection: marks the placeholder
    out["taxonomy_version"] = _taxonomy_version
    return out


# ---------------------------------------------------------------------------
# Search helper
# ---------------------------------------------------------------------------

def _search(q: str, group: str = "") -> list[dict]:
    """Search species by query string and optional group filter."""
    results = _species_list

    if group:
        results = [r for r in results
                   if r.get("taxon_group", "").lower() == group.lower()]

    if not q:
        return results

    q_norm = _normalise(q[:MAX_QUERY_CHARS])
    terms = q_norm.split()

    scored = []
    for sci_lower, common_lower, search_text, alias_norms, rec in _search_index:
        if group and rec.get("taxon_group", "").lower() != group.lower():
            continue
        if not all(t in search_text for t in terms):
            continue

        score = 0
        common_words = common_lower.split()
        sci_words = sci_lower.split()

        # Exact match on common or scientific name
        if q_norm == common_lower or q_norm == sci_lower:
            score = 200
        # Exact alias match
        elif q_norm in alias_norms:
            score = 190
        # Alias starts with query (word boundary)
        elif any(alias.startswith(q_norm + " ") for alias in alias_norms):
            score = 150
        # Common name starts with query (word boundary)
        elif common_lower.startswith(q_norm + " "):
            score = 160
        # Query is an exact word in the common name
        elif q_norm in common_words:
            score = 140
        # All terms are exact words in the common name
        elif all(t in common_words for t in terms):
            score = 130
        # Scientific name starts with query
        elif sci_lower.startswith(q_norm):
            score = 120
        # Query is an exact word in the scientific name
        elif q_norm in sci_words:
            score = 110
        # All terms appear as word prefixes in common name
        elif all(any(w.startswith(t) for w in common_words) for t in terms):
            score = 90
        # Substring match in common name
        elif q_norm in common_lower:
            score = 70
        # Substring match in scientific name
        elif q_norm in sci_lower:
            score = 60
        # Matched only in translated names
        else:
            score = 30

        # Among equal matches, more commonly recorded species first.
        score += (rec.get("commonness") or 0) / 20
        scored.append((score, rec))

    scored.sort(key=lambda x: -x[0])
    return [r for _, r in scored]


# ---------------------------------------------------------------------------
# Download endpoints
# ---------------------------------------------------------------------------

def _data_dir() -> Path:
    return ROOT / ("dev" if _dev_mode else "dist")

@app.get("/api/download/csv", tags=["Download"],
         summary="Download species metadata as CSV")
async def download_csv():
    path = release_file(_data_dir(), "csv")
    if not path.exists():
        raise HTTPException(404, "CSV file not available. Run build first.")
    return FileResponse(path, media_type="text/csv",
                        filename=path.name)

@app.get("/api/download/json", tags=["Download"],
         summary="Download species metadata as JSON")
async def download_json():
    path = release_file(_data_dir(), "json")
    if not path.exists():
        raise HTTPException(404, "JSON file not available. Run build first.")
    return FileResponse(path, media_type="application/json",
                        filename=path.name)

@app.get("/api/download/zip", tags=["Download"],
         summary="Download species metadata as ZIP (CSV + JSON)")
async def download_zip():
    path = release_file(_data_dir(), "zip")
    if not path.exists():
        raise HTTPException(404, "ZIP file not available. Run build with --no-zip disabled.")
    return FileResponse(path, media_type="application/zip",
                        filename=path.name)

@app.get("/api/download/id-changes", tags=["Download"],
         summary="Download the BirdNET ID changes since the previous version as CSV")
async def download_id_changes():
    path = id_changes_file(_data_dir())
    if not path.exists():
        raise HTTPException(404, "ID changes file not available. Run build first.")
    return FileResponse(path, media_type="text/csv",
                        filename=path.name)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main():
    import uvicorn

    parser = argparse.ArgumentParser(description="Species metadata web server")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host")
    parser.add_argument("--port", type=int, default=8000, help="Bind port")
    parser.add_argument("--workers", type=int, default=1,
                        help="Number of worker processes (incompatible with --reload)")
    parser.add_argument("--dev", action="store_true",
                        help="Load metadata from dev/ instead of dist/")
    parser.add_argument("--reload", action="store_true",
                        help="Auto-reload on code changes (single worker only)")
    args = parser.parse_args()

    if args.reload and args.workers > 1:
        parser.error("--reload and --workers > 1 are mutually exclusive")

    if args.dev:
        os.environ["SPECIES_DATA_DEV"] = "1"
    uvicorn.run(
        "web.server:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
        workers=args.workers if args.workers > 1 else None,
        ws="none",  # no WebSocket routes; uvicorn logs client addresses on rejected upgrades
    )


if __name__ == "__main__":
    main()
