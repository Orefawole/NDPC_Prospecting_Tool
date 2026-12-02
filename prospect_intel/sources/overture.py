"""Discovery from Overture Maps Places. No API key, no busy servers.

Overture publishes its places (drawn from Meta, Microsoft, OpenStreetMap and
others) as static Parquet files on Amazon S3. We download the Nigeria slice once
(about 20 MB, under a minute), cache it in data/cache/, and filter it locally,
so later runs make no network calls at all until a new monthly release is out.

Data (c) Overture Maps Foundation, CDLA Permissive 2.0. Keep the credit on
shared exports.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path

import httpx

from ..config import ROOT, settings
from ..util import domain_of
from .osm import STATE_AREAS, collapse_branches, resolve_states

CATALOG_URL = "https://stac.overturemaps.org/catalog.json"
FALLBACK_RELEASE = "2026-11-18.0"
BUCKET = "overturemaps-us-west-2"
CACHE_DIR = ROOT / "data" / "cache"
NIGERIA_BBOX = (2.6, 4.2, 14.7, 13.95)  # xmin, ymin, xmax, ymax
COLUMNS = ["id", "names", "taxonomy", "websites", "phones", "addresses",
           "confidence", "operating_status", "bbox"]

# Links that are not a business's own site and can't be crawled for evidence.
NOT_A_WEBSITE = re.compile(
    r"(^|\.)(facebook|fb|instagram|twitter|x|tiktok|youtube|youtu|linkedin|wa|whatsapp|t|"
    r"linktr|bit|wa\.link|gmail|yahoo|google|goo|tinyurl|beacons|snapchat|pinterest|"
    r"threads|telegram)\.(com|me|ee|ly|be|gl|link|net|ai|org)$"
    r"|(^|\.)(chat\.whatsapp\.com|wa\.link|g\.page|maps\.app\.goo\.gl)$",
    re.I,
)

STATE_BY_ISO = {iso: state for state, iso in STATE_AREAS.items()}
REGION_NAMES = {"fct": "Abuja", "federal capital territory": "Abuja", "abuja": "Abuja"}

# Cities and districts that show up as `locality` when the state is missing.
LOCALITY_STATE = {
    "lagos": "Lagos", "ikeja": "Lagos", "lekki": "Lagos", "victoria island": "Lagos", "ikoyi": "Lagos",
    "yaba": "Lagos", "surulere": "Lagos", "ikorodu": "Lagos", "festac": "Lagos", "ajah": "Lagos",
    "apapa": "Lagos", "maryland": "Lagos", "gbagada": "Lagos", "magodo": "Lagos", "agege": "Lagos",
    "badagry": "Lagos", "epe": "Lagos", "oshodi": "Lagos", "ikotun": "Lagos", "alimosho": "Lagos",
    "abuja": "Abuja", "garki": "Abuja", "wuse": "Abuja", "maitama": "Abuja", "asokoro": "Abuja",
    "gwarinpa": "Abuja", "kubwa": "Abuja", "gwagwalada": "Abuja", "jabi": "Abuja", "lugbe": "Abuja",
    "port harcourt": "Rivers", "obio-akpor": "Rivers", "bonny": "Rivers", "ibadan": "Oyo",
    "ogbomosho": "Oyo", "oyo": "Oyo", "kano": "Kano", "benin city": "Edo", "benin": "Edo",
    "enugu": "Enugu", "nsukka": "Enugu", "kaduna": "Kaduna", "zaria": "Kaduna", "uyo": "Akwa Ibom",
    "eket": "Akwa Ibom", "owerri": "Imo", "ilorin": "Kwara", "jos": "Plateau", "calabar": "Cross River",
    "abeokuta": "Ogun", "ota": "Ogun", "sango ota": "Ogun", "sagamu": "Ogun", "ijebu ode": "Ogun",
    "mowe": "Ogun", "ibafo": "Ogun", "warri": "Delta", "asaba": "Delta", "sapele": "Delta",
    "ughelli": "Delta", "onitsha": "Anambra", "awka": "Anambra", "nnewi": "Anambra", "aba": "Abia",
    "umuahia": "Abia", "akure": "Ondo", "ondo": "Ondo", "owo": "Ondo", "makurdi": "Benue",
    "osogbo": "Osun", "oshogbo": "Osun", "ile-ife": "Osun", "ile ife": "Osun", "ilesa": "Osun",
    "yenagoa": "Bayelsa", "ado ekiti": "Ekiti", "ado-ekiti": "Ekiti", "maiduguri": "Borno",
    "abakaliki": "Ebonyi", "lokoja": "Kogi", "okene": "Kogi", "minna": "Niger", "suleja": "Niger",
    "bida": "Niger", "lafia": "Nasarawa", "keffi": "Nasarawa", "mararaba": "Nasarawa",
    "bauchi": "Bauchi", "gombe": "Gombe", "yola": "Adamawa", "jalingo": "Taraba", "sokoto": "Sokoto",
    "katsina": "Katsina", "dutse": "Jigawa", "birnin kebbi": "Kebbi", "gusau": "Zamfara",
    "damaturu": "Yobe", "potiskum": "Yobe",
}

# State capitals (lat, lon): last resort when a place has no state or known city.
CAPITALS = {
    "Abia": (5.53, 7.49), "Adamawa": (9.21, 12.48), "Akwa Ibom": (5.04, 7.91), "Anambra": (6.21, 7.07),
    "Bauchi": (10.31, 9.84), "Bayelsa": (4.92, 6.26), "Benue": (7.73, 8.54), "Borno": (11.83, 13.15),
    "Cross River": (4.95, 8.32), "Delta": (6.20, 6.73), "Ebonyi": (6.32, 8.11), "Edo": (6.34, 5.63),
    "Ekiti": (7.62, 5.22), "Enugu": (6.44, 7.50), "Abuja": (9.06, 7.49), "Gombe": (10.29, 11.17),
    "Imo": (5.48, 7.03), "Jigawa": (11.76, 9.34), "Kaduna": (10.52, 7.44), "Kano": (12.00, 8.52),
    "Katsina": (12.99, 7.60), "Kebbi": (12.45, 4.20), "Kogi": (7.80, 6.74), "Kwara": (8.50, 4.55),
    "Lagos": (6.55, 3.40), "Nasarawa": (8.49, 8.52), "Niger": (9.61, 6.56), "Ogun": (7.15, 3.35),
    "Ondo": (7.25, 5.20), "Osun": (7.77, 4.56), "Oyo": (7.38, 3.95), "Plateau": (9.90, 8.86),
    "Rivers": (4.82, 7.03), "Sokoto": (13.06, 5.24), "Taraba": (8.89, 11.36), "Yobe": (11.75, 11.96),
    "Zamfara": (12.16, 6.66),
}

# Finance categories that aren't data-heavy businesses worth prospecting.
FINANCE_SKIP = ("/atm", "/accountant", "/appraisal_service", "/real_estate_investment", "/tax_")


@dataclass
class OvertureResult:
    ref: str
    name: str
    address: str | None
    website: str | None
    phone: str | None
    sector: str
    subsector: str
    city: str  # holds the state, as with OpenStreetMap results


def latest_release(client: httpx.Client | None = None) -> str:
    try:
        r = (client or httpx).get(CATALOG_URL, timeout=30)
        r.raise_for_status()
        return r.json()["latest"]
    except Exception:
        return FALLBACK_RELEASE


def cache_path(release: str) -> Path:
    return CACHE_DIR / f"overture_places_NG_{release}.parquet"


def download(release: str, progress=None) -> Path:
    """Fetch the Nigeria slice of a release from S3 (anonymous) into the cache."""
    import pyarrow.dataset as ds
    import pyarrow.fs as pafs
    import pyarrow.parquet as pq

    out = cache_path(release)
    if out.exists():
        return out
    if progress:
        progress(f"Downloading Nigerian places from Overture Maps release {release} (about 20 MB, once per release)...")
    s3 = pafs.S3FileSystem(anonymous=True, region="us-west-2")
    data = ds.dataset(f"{BUCKET}/release/{release}/theme=places/type=place/", filesystem=s3, format="parquet")
    xmin, ymin, xmax, ymax = NIGERIA_BBOX
    f = ((ds.field("bbox", "xmin") > xmin) & (ds.field("bbox", "xmax") < xmax)
         & (ds.field("bbox", "ymin") > ymin) & (ds.field("bbox", "ymax") < ymax))
    table = data.to_table(columns=COLUMNS, filter=f)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".part")
    pq.write_table(table, tmp)
    tmp.replace(out)
    for old in CACHE_DIR.glob("overture_places_NG_*.parquet"):  # keep only the newest release
        if old != out:
            old.unlink(missing_ok=True)
    return out


def load_rows(release: str | None = None, refresh: bool = False, progress=None) -> list[dict]:
    """Nigerian place records as plain dicts, from the cache (downloading if needed)."""
    import pyarrow.parquet as pq

    release = release or latest_release()
    path = cache_path(release)
    if refresh and path.exists():
        path.unlink()
    if not path.exists():
        cached = sorted(CACHE_DIR.glob("overture_places_NG_*.parquet"))
        try:
            path = download(release, progress)
        except Exception as e:  # offline: fall back to an older cached release
            if not cached:
                raise RuntimeError(f"Could not download Overture Maps data: {e}") from e
            path = cached[-1]
            if progress:
                progress(f"  download failed ({type(e).__name__}); using cached {path.name}")
    elif progress:
        progress(f"Using cached Overture Maps data ({path.name})")
    return pq.read_table(path).to_pylist()


def pick_website(urls) -> str | None:
    for u in urls or []:
        if not u:
            continue
        u = u.strip()
        if not u.startswith("http"):
            u = "https://" + u
        host = domain_of(u)
        if host and "." in host and not NOT_A_WEBSITE.search(host):
            return u
    return None


def classify(hierarchy: list[str] | None, name: str) -> tuple[str, str] | None:
    """(sector, subsector) for the tool's three sectors, or None to skip."""
    h = "/".join(hierarchy or [])
    n = name.lower()
    if "insurance" in h or re.search(r"insurance|assurance|\bhmo\b|health maintenance", n):
        if re.search(r"\bhmo\b|health maintenance", n):
            return "insurance", "hmo"
        if "broker" in n:
            return "insurance", "insurance_broker"
        return "insurance", "insurer"
    if h.startswith("services_and_business/financial_service"):
        if any(s in h for s in FINANCE_SKIP):
            return None
        if re.search(r"microfinance|\bmfb\b", n):
            return "finance", "microfinance_bank"
        if "mortgage" in n or "mortgage" in h:
            return "finance", "mortgage_bank"
        if "bank_or_credit_union" in h or re.search(r"\bbank\b", n):
            return "finance", "commercial_bank"
        if "money_transfer" in h or re.search(r"pay|wallet|remit", n):
            return "finance", "payment_service"
        if re.search(r"invest|broker|trust|advis", h) or re.search(r"asset|capital|invest|securities|pension", n):
            return "finance", "investment_firm"
        return "finance", "fintech"
    if h.startswith("health_care") or "pharmacy" in h:
        if "pharmacy" in h:
            return "health", "pharmacy"
        if "fertility" in h or re.search(r"fertility|ivf", n):
            return "health", "fertility_clinic"
        if re.search(r"diagnostic|laborator", h) or re.search(r"diagnost|laborator|\blab\b|scan|imaging", n):
            return "health", "diagnostic_lab"
        if "hospital" in h or "hospital" in n:
            return "health", "hospital"
        return "health", "specialist_clinic"
    return None


def state_for(address: dict | None, bbox: dict | None) -> str | None:
    """State from the address's region, else its city, else the nearest state capital."""
    address = address or {}
    region = (address.get("region") or "").strip()
    if region:
        code = region.upper() if region.upper().startswith("NG-") else f"NG-{region.upper()}"
        if code in STATE_BY_ISO:
            return STATE_BY_ISO[code]
        key = region.lower().removesuffix(" state").strip()
        hit = REGION_NAMES.get(key) or next((s for s in STATE_AREAS if s.lower() == key), None)
        if hit:
            return hit
    loc = (address.get("locality") or "").strip().lower()
    if loc in LOCALITY_STATE:
        return LOCALITY_STATE[loc]
    if not bbox:
        return None
    lat = (bbox["ymin"] + bbox["ymax"]) / 2
    lon = (bbox["xmin"] + bbox["xmax"]) / 2
    return min(CAPITALS, key=lambda s: math.hypot(CAPITALS[s][0] - lat, (CAPITALS[s][1] - lon) * math.cos(math.radians(lat))))


def parse(rows: list[dict], min_confidence: float = 0.0) -> list[OvertureResult]:
    out = []
    for row in rows:
        addrs = row.get("addresses") or []
        addr = addrs[0] if addrs else {}
        if (addr.get("country") or "NG") != "NG" or not addrs:
            continue
        if row.get("operating_status") == "permanently_closed":
            continue
        if (row.get("confidence") or 0) < min_confidence:
            continue
        name = ((row.get("names") or {}).get("primary") or "").strip()
        if not name:
            continue
        kind = classify((row.get("taxonomy") or {}).get("hierarchy"), name)
        if not kind:
            continue
        state = state_for(addr, row.get("bbox"))
        if not state:
            continue
        phones = row.get("phones") or []
        out.append(OvertureResult(
            ref=f"overture:{row['id']}",
            name=name,
            address=addr.get("freeform") or None,
            website=pick_website(row.get("websites")),
            phone=phones[0] if phones else None,
            sector=kind[0],
            subsector=kind[1],
            city=state,
        ))
    return out


def discover_batches(sectors=None, cities=None, website_only: bool = True, rows=None,
                     min_confidence: float = 0.0, refresh: bool = False, progress=None):
    """Yield (state, sector, results, error) like osm.discover_batches, so the CLI
    saves the same way. rows: pre-loaded records (tests); otherwise read the cache."""
    sectors = sectors or settings.sectors
    states = resolve_states(cities)
    if rows is None:
        rows = load_rows(refresh=refresh, progress=progress)
    results = parse(rows, min_confidence)
    grouped: dict[tuple[str, str], list[OvertureResult]] = {}
    for r in results:
        grouped.setdefault((r.city, r.sector), []).append(r)
    for i, state in enumerate(states, 1):
        for sector in sectors:
            every = collapse_branches(grouped.get((state, sector), []))
            batch = [r for r in every if r.website] if website_only else every
            if progress:
                progress(f"[{i}/{len(states)}] {state}: {sector}: {len(every)} businesses, "
                         f"{sum(1 for r in every if r.website)} with websites")
            yield state, sector, batch, None


def discover(sectors=None, cities=None, website_only: bool = True, rows=None,
             min_confidence: float = 0.0) -> list[OvertureResult]:
    out: list[OvertureResult] = []
    for _, _, batch, _ in discover_batches(sectors, cities, website_only, rows, min_confidence):
        out.extend(batch)
    return out
