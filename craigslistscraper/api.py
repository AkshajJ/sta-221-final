import requests
import json
import re
import os
from datetime import datetime, timezone
from typing import List, Dict, Optional, Tuple, Any

from .ad import Ad

cs_dir = os.path.dirname(os.path.abspath(__file__))

KNOWN_MAKES = [
    "acura", "alfa romeo", "aston martin", "audi", "bentley", "bmw", "buick",
    "cadillac", "chevrolet", "chevy", "chrysler", "dodge", "ferrari", "fiat",
    "ford", "genesis", "gmc", "honda", "hyundai", "infiniti", "jaguar", "jeep",
    "kia", "lamborghini", "land rover", "lexus", "lincoln", "lotus", "maserati",
    "mazda", "mclaren", "mercedes-benz", "mercedes", "mercury", "mini", "mitsubishi",
    "nissan", "oldsmobile", "plymouth", "pontiac", "porsche", "ram", "rolls-royce",
    "saab", "saturn", "scion", "subaru", "suzuki", "tesla", "toyota", "volkswagen",
    "vw", "volvo"
]

MAKE_NORMALIZATION = {
    "chevy": "chevrolet",
    "vw": "volkswagen",
    "mercedes": "mercedes-benz"
}


def get_us_areas() -> List[Dict]:
    """Return list of all Craigslist areas in the US from data/areas.json."""
    areas_path = os.path.join(cs_dir, "data", "areas.json")
    with open(areas_path, "r", encoding="utf-8") as f:
        areas = json.load(f)
    return [a for a in areas if a.get("Country") == "US"]


def get_area_by_hostname(hostname: str) -> Optional[Dict]:
    """Find a US area by its Craigslist hostname (e.g., 'sfbay', 'minneapolis')."""
    hostname = hostname.lower().strip()
    for area in get_us_areas():
        if area.get("Hostname", "").lower() == hostname:
            return area
        if area.get("ShortDescription", "").lower() == hostname:
            return area
    return None


def parse_vehicle_title(title: str, seo_slug: str = "") -> Dict[str, Optional[Any]]:
    """Extract year, make, and model from a Craigslist car listing title or SEO slug."""
    text = (title or "").strip()
    clean_text = re.sub(r"[*_\-–/|]+", " ", text).lower()
    
    # Extract 4-digit year (1900-2030)
    year = None
    year_match = re.search(r"\b(19\d{2}|20[0-3]\d)\b", clean_text)
    if year_match:
        year = int(year_match.group(1))
    elif seo_slug:
        slug_clean = seo_slug.replace("-", " ")
        year_match = re.search(r"\b(19\d{2}|20[0-3]\d)\b", slug_clean)
        if year_match:
            year = int(year_match.group(1))

    # Extract make
    found_make = None
    model = None
    for make in sorted(KNOWN_MAKES, key=len, reverse=True):
        # Match make as whole word
        pattern = r"\b" + re.escape(make) + r"\b"
        m = re.search(pattern, clean_text)
        if m:
            found_make = MAKE_NORMALIZATION.get(make, make)
            # What follows the make could be the model
            post_make = clean_text[m.end():].strip()
            # Take up to first 2-3 words, avoiding years, prices, or trim buzzwords
            words = post_make.split()
            filtered_words = []
            for w in words[:4]:
                if re.match(r"^\d{4}$", w):
                    continue
                if any(x in w for x in ["awd", "4wd", "fwd", "rwd", "miles", "clean", "runs"]):
                    break
                filtered_words.append(w)
            if filtered_words:
                model = " ".join(filtered_words).title()
            break

    # If make not found in title, try seo_slug
    if not found_make and seo_slug:
        slug_clean = seo_slug.replace("-", " ").lower()
        for make in sorted(KNOWN_MAKES, key=len, reverse=True):
            pattern = r"\b" + re.escape(make) + r"\b"
            if re.search(pattern, slug_clean):
                found_make = MAKE_NORMALIZATION.get(make, make)
                break

    return {
        "year": year,
        "make": found_make.title() if found_make else None,
        "model": model
    }


class AreaSearch:
    """High-speed Craigslist search client using the official sapi endpoint.
    Retrieves and decodes hundreds to thousands of listings in 1-2 HTTP requests.
    """
    SAPI_BASE = "https://sapi.craigslist.org/web/v8/postings/search"

    def __init__(
        self,
        city: str = "minneapolis",
        area_id: Optional[int] = None,
        category: str = "cta",
        purveyor: Optional[str] = None,
        headers: Optional[Dict] = None
    ) -> None:
        self.city = city.lower().strip()
        self.category = category  # 'cta' = all cars/trucks, 'cto' = owner, 'ctd' = dealer
        self.purveyor = purveyor   # 'owner', 'dealer', or None
        self.headers = headers or {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}

        # Resolve area
        self.area_info = get_area_by_hostname(self.city)
        if area_id is not None:
            self.area_id = area_id
        elif self.area_info:
            self.area_id = self.area_info["AreaID"]
        else:
            raise ValueError(f"Unknown Craigslist area hostname: '{self.city}'. Check get_us_areas().")

        self.region = self.area_info.get("Region") if self.area_info else None
        self.area_name = self.area_info.get("Description") if self.area_info else self.city

    def fetch_listings(self, limit: Optional[int] = None, load_all: bool = False) -> List[Dict]:
        """Fetch listings for this area.
        
        Args:
            limit: Maximum listings to return (None for all available in first batch/all).
            load_all: If True, uses cacheId and searchBatch to paginate through full area catalog.
        """
        params = f"searchPath={self.category}&lang=en&cc=US"
        if self.purveyor:
            params += f"&purveyor={self.purveyor}"

        # 1. Quick full request (returns first 360 items with full metadata + cache metadata)
        url = f"{self.SAPI_BASE}/full?batch={self.area_id}-0-360-0-0&{params}"
        resp = requests.get(url, headers=self.headers)
        if resp.status_code != 200:
            raise RuntimeError(f"Craigslist sapi search failed ({resp.status_code}): {resp.text}")

        res_json = resp.json()
        data = res_json.get("data", {})
        decode = data.get("decode", {})
        raw_items = data.get("items", [])
        total_count = data.get("totalResultCount", len(raw_items))
        cache_ts = data.get("cacheTs", 0)

        listings = self._decode_items(raw_items, decode)

        # If user only wanted first batch or limit <= len(listings)
        if not load_all or (limit and len(listings) >= limit) or len(listings) >= total_count:
            if limit:
                return listings[:limit]
            return listings

        # 2. To load full catalog beyond 360, fetch the full cache ID
        url_all = f"{self.SAPI_BASE}/full?batch={self.area_id}-{cache_ts}-0-0-0&{params}"
        resp_all = requests.get(url_all, headers=self.headers)
        if resp_all.status_code != 200:
            return listings

        data_all = resp_all.json().get("data", {})
        cache_id = data_all.get("cacheId")
        decode_all = data_all.get("decode", decode)
        max_posted_ts = decode_all.get("maxPostedDate", 0)

        if not cache_id:
            return listings

        # Paginate in increments of 360 using searchBatch
        current_offset = len(listings)
        while current_offset < total_count:
            if limit and len(listings) >= limit:
                break
            batch_size = 360
            batch_str = f"{self.area_id}-{current_offset}-{batch_size}-0-0-{max_posted_ts}-{cache_ts}"
            batch_url = f"{self.SAPI_BASE}/batch?batch={batch_str}&cacheId={cache_id}&lang=en&cc=US"
            b_resp = requests.get(batch_url, headers=self.headers)
            if b_resp.status_code != 200:
                break
            b_data = b_resp.json().get("data", {})
            b_batch = b_data.get("batch", [])
            if not b_batch:
                break

            decoded_batch = self._decode_batch_items(b_batch, decode_all)
            listings.extend(decoded_batch)
            current_offset += len(b_batch)

        if limit:
            return listings[:limit]
        return listings

    def _decode_items(self, raw_items: List, decode: Dict) -> List[Dict]:
        """Decode primary search items using Craigslist v8 decode schema."""
        min_pid = decode.get("minPostingId", 0)
        min_posted_date = decode.get("minPostedDate", 0)
        locations = decode.get("locations", [])
        loc_descs = decode.get("locationDescriptions", [])
        neighborhoods = decode.get("neighborhoods", [])
        version = decode.get("version", 1)

        parsed_locs = {}
        for idx, loc in enumerate(locations):
            if loc and isinstance(loc, list) and len(loc) >= 3:
                parsed_locs[str(idx)] = {
                    "areaId": loc[0],
                    "hostname": loc[1],
                    "subareaAbbr": loc[2]
                }
            else:
                parsed_locs[str(idx)] = {}

        results = []
        g = 5 if version == 1 else 6

        for raw in raw_items:
            item = list(raw)
            pid = min_pid + item[0]
            posted_ts = min_posted_date + item[1]
            cat_id = item[2]
            price = float(item[3]) if item[3] != -1 else None

            loc_str = str(item[4])
            loc_parts = loc_str.split("~")
            idx_parts = loc_parts[0].split(":")

            loc_info = dict(parsed_locs.get(idx_parts[0], {}))
            if len(idx_parts) > 1 and idx_parts[1].isdigit():
                desc_idx = int(idx_parts[1])
                loc_info["description"] = loc_descs[desc_idx] if desc_idx < len(loc_descs) else ""
            if len(idx_parts) > 2 and idx_parts[2].isdigit():
                neigh_idx = int(idx_parts[2])
                loc_info["neighborhood"] = neighborhoods[neigh_idx] if neigh_idx < len(neighborhoods) else ""

            lat = float(loc_parts[1]) if len(loc_parts) > 1 else None
            lon = float(loc_parts[2]) if len(loc_parts) > 2 else None

            record = {
                "posting_id": pid,
                "posted_date": datetime.fromtimestamp(posted_ts, tz=timezone.utc).isoformat(),
                "category_id": cat_id,
                "price": price,
                "latitude": lat,
                "longitude": lon,
                "city": self.city,
                "state": self.region,
                "area_name": self.area_name,
                "location": loc_info.get("description", ""),
                "hostname": loc_info.get("hostname", self.city),
                "subarea": loc_info.get("subareaAbbr", ""),
                "area_id": loc_info.get("areaId", self.area_id),
                "title": "",
                "odometer": None,
                "posting_uuid": None,
                "image_ids": [],
                "seo": "",
                "url": ""
            }

            while len(item) > g:
                elem = item.pop()
                if isinstance(elem, str):
                    record["title"] = elem
                elif isinstance(elem, list) and len(elem) > 0:
                    tag = elem[0]
                    vals = elem[1:]
                    if tag == 13 and vals:
                        record["posting_uuid"] = vals[0]
                    elif tag == 4:
                        record["image_ids"] = vals
                    elif tag == 6 and vals:
                        record["seo"] = vals[0]
                    elif tag == 9 and vals:
                        record["odometer"] = int(vals[0])
                    elif tag == 10 and vals:
                        record["price_string"] = vals[0]

            if record.get("seo") and record.get("posting_uuid"):
                record["url"] = f"https://www.craigslist.org/view/d/{record['seo']}/{record['posting_uuid']}"
            elif record.get("hostname") and record.get("posting_id"):
                record["url"] = f"https://{record['hostname']}.craigslist.org/{self.category}/{record['posting_id']}.html"

            # Parse vehicle specifics from title / seo
            v_info = parse_vehicle_title(record["title"], record["seo"])
            record["year"] = v_info["year"]
            record["make"] = v_info["make"]
            record["model"] = v_info["model"]

            results.append(record)

        return results

    def _decode_batch_items(self, batch_items: List, decode: Dict) -> List[Dict]:
        """Decode items returned from /search/batch endpoint."""
        min_pid = decode.get("minPostingId", 0)
        results = []

        for item in batch_items:
            # batch format: [pid_delta, title, [tag, val], ...]
            if not isinstance(item, list) or len(item) < 2:
                continue
            pid = min_pid + item[0]
            title = item[1] if isinstance(item[1], str) else ""

            record = {
                "posting_id": pid,
                "title": title,
                "city": self.city,
                "state": self.region,
                "area_name": self.area_name,
                "area_id": self.area_id,
                "odometer": None,
                "posting_uuid": None,
                "image_ids": [],
                "seo": "",
                "url": ""
            }

            for elem in item[2:]:
                if isinstance(elem, list) and len(elem) > 0:
                    tag = elem[0]
                    vals = elem[1:]
                    if tag == 13 and vals:
                        record["posting_uuid"] = vals[0]
                    elif tag == 4:
                        record["image_ids"] = vals
                    elif tag == 6 and vals:
                        record["seo"] = vals[0]
                    elif tag == 9 and vals:
                        record["odometer"] = int(vals[0])
                    elif tag == 10 and vals:
                        record["price_string"] = vals[0]

            if record.get("seo") and record.get("posting_uuid"):
                record["url"] = f"https://www.craigslist.org/view/d/{record['seo']}/{record['posting_uuid']}"

            v_info = parse_vehicle_title(record["title"], record["seo"])
            record["year"] = v_info["year"]
            record["make"] = v_info["make"]
            record["model"] = v_info["model"]

            results.append(record)

        return results


def search_area(
    city: str = "minneapolis",
    category: str = "cta",
    purveyor: Optional[str] = None,
    limit: Optional[int] = None,
    load_all: bool = False
) -> List[Dict]:
    """Convenience function to search an area by city hostname."""
    searcher = AreaSearch(city=city, category=category, purveyor=purveyor)
    return searcher.fetch_listings(limit=limit, load_all=load_all)
