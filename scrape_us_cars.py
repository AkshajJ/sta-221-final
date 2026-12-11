#!/usr/bin/env python3
"""
Craigslist US Cars & Trucks Scraper for Data Science Projects
Author: CraigslistScraper Project
Supports high-speed nationwide batch retrieval via Craigslist v8 search API,
optional deep attribute scraping (VIN, cylinders, fuel, transmission, etc.),
incremental CSV/JSON saving, and checkpoint/resume capability.
"""

import os
import sys
import time
import argparse
import random
import json
import csv
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import List, Dict, Optional, Set

# Ensure local package is in sys.path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import craigslistscraper as cs
from craigslistscraper.ad import fetch_ad

TOP_50_METROS = [
    "sfbay", "losangeles", "newyork", "chicago", "dallas", "houston",
    "seattle", "phoenix", "minneapolis", "atlanta", "denver", "sandiego",
    "portland", "miami", "austin", "philadelphia", "boston", "detroit",
    "lasvegas", "washingtondc", "sacramento", "raleigh", "charlotte",
    "orlando", "tampa", "cleveland", "cincinnati", "columbus", "indianapolis",
    "kansascity", "stlouis", "nashville", "pittsburgh", "baltimore",
    "milwaukee", "sanantonio", "saltlakecity", "providence", "oklahomacity",
    "richmond", "louisville", "memphis", "birmingham", "albuquerque",
    "buffalo", "hartford", "tucson", "fresno", "honolulu", "omaha"
]

DEFAULT_FIELDS = [
    "posting_id", "posted_date", "city", "state", "area_name", "title",
    "price", "year", "make", "model", "odometer", "location",
    "latitude", "longitude", "url", "subarea", "image_count"
]

DEEP_FIELDS = [
    "cylinders", "drive", "fuel", "transmission", "type",
    "title_status", "condition", "paint_color", "vin"
]


def parse_args():
    parser = argparse.ArgumentParser(
        description="Scrape Craigslist Cars & Trucks listings across the US for Data Science."
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--all-us",
        action="store_true",
        help="Scrape all 413 Craigslist metropolitan areas across the United States."
    )
    group.add_argument(
        "--top-metros",
        type=int,
        metavar="N",
        default=None,
        help="Scrape top N major US metro areas (e.g. 10, 25, 50)."
    )
    group.add_argument(
        "--cities",
        type=str,
        help="Comma-separated Craigslist city hostnames (e.g. 'sfbay,austin,chicago')."
    )
    group.add_argument(
        "--states",
        type=str,
        help="Comma-separated 2-letter state codes (e.g. 'CA,TX,FL,NY')."
    )

    parser.add_argument(
        "--type",
        choices=["cta", "cto", "ctd"],
        default="cta",
        help="'cta' = all cars/trucks, 'cto' = by owner, 'ctd' = by dealer (default: cta)"
    )
    parser.add_argument(
        "--limit-per-city",
        type=int,
        default=None,
        help="Maximum listings to scrape per city (useful for quick testing/balanced sampling)."
    )
    parser.add_argument(
        "--load-all",
        action="store_true",
        help="Paginate through the entire catalog of each city (can be thousands per city)."
    )
    parser.add_argument(
        "--deep",
        action="store_true",
        help="Fetch individual ad pages to extract deep attributes (fuel, transmission, cylinders, VIN, etc.)."
    )
    parser.add_argument(
        "--deep-workers",
        type=int,
        default=4,
        help="Number of concurrent worker threads for deep fetching (default: 4)."
    )
    parser.add_argument(
        "--output",
        type=str,
        default="craigslist_cars.csv",
        help="Output filepath (e.g. 'craigslist_cars.csv' or 'craigslist_cars.jsonl')."
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=1.0,
        help="Polite delay in seconds between city requests (default: 1.0s)."
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Resume scraping, skipping already recorded posting IDs in the output file."
    )

    return parser.parse_args()


def get_target_areas(args, all_us_areas: List[Dict]) -> List[Dict]:
    """Filter US areas based on CLI flags."""
    if args.all_us:
        return all_us_areas

    if args.top_metros:
        n = min(args.top_metros, len(TOP_50_METROS))
        chosen_hostnames = set(TOP_50_METROS[:n])
        return [a for a in all_us_areas if a.get("Hostname", "").lower() in chosen_hostnames]

    if args.cities:
        city_set = {c.strip().lower() for c in args.cities.split(",")}
        targets = [a for a in all_us_areas if a.get("Hostname", "").lower() in city_set]
        if not targets:
            print(f"[!] Warning: None of the specified cities {city_set} were found in US areas.")
        return targets

    if args.states:
        state_set = {s.strip().upper() for s in args.states.split(",")}
        return [a for a in all_us_areas if a.get("Region", "").upper() in state_set]

    # Default: Top 10 metros for a fast, representative sample
    print("[*] No targeting specified. Defaulting to top 10 US metros. Use --all-us for nationwide.")
    chosen_hostnames = set(TOP_50_METROS[:10])
    return [a for a in all_us_areas if a.get("Hostname", "").lower() in chosen_hostnames]


def load_existing_pids(filepath: str) -> Set[int]:
    """Read existing posting IDs from output file for resuming."""
    pids = set()
    if not os.path.exists(filepath):
        return pids

    if filepath.endswith(".csv"):
        try:
            with open(filepath, "r", encoding="utf-8", errors="ignore") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    pid = row.get("posting_id")
                    if pid and pid.isdigit():
                        pids.add(int(pid))
        except Exception as e:
            print(f"[!] Error reading resume file {filepath}: {e}")
    elif filepath.endswith(".jsonl") or filepath.endswith(".json"):
        try:
            with open(filepath, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    try:
                        obj = json.loads(line)
                        if "posting_id" in obj:
                            pids.add(int(obj["posting_id"]))
                    except Exception:
                        pass
        except Exception as e:
            print(f"[!] Error reading resume JSON file: {e}")

    return pids


def enrich_ad_deep(ad_record: Dict) -> Dict:
    """Visit ad URL and extract granular attributes."""
    url = ad_record.get("url")
    if not url:
        return ad_record

    try:
        ad = fetch_ad(url)
        attrs = ad.attributes or {}
        ad_record["cylinders"] = attrs.get("cylinders")
        ad_record["drive"] = attrs.get("drive")
        ad_record["fuel"] = attrs.get("fuel")
        ad_record["transmission"] = attrs.get("transmission")
        ad_record["type"] = attrs.get("type")
        ad_record["title_status"] = attrs.get("title status")
        ad_record["condition"] = attrs.get("condition")
        ad_record["paint_color"] = attrs.get("paint color")
        ad_record["vin"] = attrs.get("VIN")
        ad_record["description"] = (ad.description or "").strip()
        if not ad_record.get("odometer") and attrs.get("odometer"):
            try:
                ad_record["odometer"] = int(attrs["odometer"].replace(",", ""))
            except Exception:
                pass
    except Exception:
        pass

    return ad_record


def write_records_csv(filepath: str, records: List[Dict], fields: List[str], write_header: bool):
    with open(filepath, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        if write_header:
            writer.writeheader()
        for r in records:
            writer.writerow(r)


def write_records_jsonl(filepath: str, records: List[Dict]):
    with open(filepath, "a", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r) + "\n")


def main():
    args = parse_args()
    all_us_areas = cs.get_us_areas()
    target_areas = get_target_areas(args, all_us_areas)

    if not target_areas:
        print("[!] No target areas to scrape. Exiting.")
        return

    output_path = os.path.abspath(args.output)
    is_csv = output_path.endswith(".csv")
    fields = list(DEFAULT_FIELDS)
    if args.deep:
        fields.extend(DEEP_FIELDS)

    existing_pids: Set[int] = set()
    write_header = not os.path.exists(output_path)
    if args.resume and os.path.exists(output_path):
        existing_pids = load_existing_pids(output_path)
        print(f"[*] Resuming: Found {len(existing_pids):,} existing listings already saved.")
        write_header = False

    print("=" * 70)
    print(" Craigslist US Cars & Trucks Scraper")
    print("=" * 70)
    print(f"• Target areas    : {len(target_areas)} areas")
    print(f"• Category        : {args.type}")
    print(f"• Limit per city  : {args.limit_per_city or 'Unlimited (batch size / all)'}")
    print(f"• Load all catalog: {args.load_all}")
    print(f"• Deep scraping   : {'Enabled (fetching individual ad pages)' if args.deep else 'Disabled (fast SAPI metadata)'}")
    print(f"• Output file     : {output_path}")
    print("=" * 70)

    total_scraped = 0
    start_time = time.time()

    for idx, area in enumerate(target_areas, 1):
        city = area.get("Hostname")
        state = area.get("Region", "US")
        desc = area.get("ShortDescription") or area.get("Description") or city
        print(f"\n[{idx}/{len(target_areas)}] Fetching {city} ({desc}, {state})...", end="", flush=True)

        try:
            searcher = cs.AreaSearch(city=city, category=args.type)
            listings = searcher.fetch_listings(limit=args.limit_per_city, load_all=args.load_all)
        except Exception as e:
            print(f" ERROR: {e}")
            continue

        # Format image_count & filter out existing
        new_listings = []
        for item in listings:
            pid = item.get("posting_id")
            if pid in existing_pids:
                continue
            item["image_count"] = len(item.get("image_ids", []))
            new_listings.append(item)
            existing_pids.add(pid)

        print(f" found {len(listings):,} listings ({len(new_listings):,} new).", end="", flush=True)

        if not new_listings:
            time.sleep(args.delay)
            continue

        # Deep enrichment if requested
        if args.deep:
            print(f" Enriching {len(new_listings)} ads with {args.deep_workers} threads...", end="", flush=True)
            enriched = []
            with ThreadPoolExecutor(max_workers=args.deep_workers) as executor:
                futures = {executor.submit(enrich_ad_deep, ad): ad for ad in new_listings}
                for f in as_completed(futures):
                    enriched.append(f.result())
            new_listings = enriched

        # Incremental save
        if is_csv:
            write_records_csv(output_path, new_listings, fields, write_header)
            write_header = False
        else:
            write_records_jsonl(output_path, new_listings)

        total_scraped += len(new_listings)
        print(f" Saved! (Total scraped: {total_scraped:,})")

        # Polite delay with jitter
        jitter = random.uniform(0.8, 1.2) * args.delay
        time.sleep(jitter)

    elapsed = time.time() - start_time
    print("\n" + "=" * 70)
    print(f" Scraping Completed in {elapsed:.1f} seconds ({elapsed/60:.2f} minutes)!")
    print(f" Total new listings saved: {total_scraped:,}")
    print(f" Saved to file           : {output_path}")
    print("=" * 70)


if __name__ == "__main__":
    main()
