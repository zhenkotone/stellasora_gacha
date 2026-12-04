"""Update the data-only pack served from assets/ and bundled into the app."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from stellasora_toolkit.resource_manager import (  # noqa: E402
    ASSET_FOLDERS,
    MANIFEST_NAME,
    MAX_IMAGE_BYTES,
    MAX_MANIFEST_BYTES,
    _atomic_write,
    image_hash,
    parse_pack,
)


API = "https://api.ennead.cc/stella"
ASSETS = ROOT / "assets"
EXCLUDED_TRAVELERS = {997, 998, 999}


def read_source(url: str, limit: int) -> bytes:
    request = Request(url, headers={"User-Agent": "StellaSoraToolkit/1.0"})
    with urlopen(request, timeout=20) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"source response too large: {url}")
    return data


def read_json(endpoint: str, lang: str = "cn"):
    return json.loads(read_source(f"{API}/{endpoint}?lang={lang}", MAX_MANIFEST_BYTES))


def enroll_banners(source: dict, banners: dict[int, dict]) -> None:
    live: dict[int, dict] = {}
    for section in ("ended", "current", "upcoming"):
        for row in source[section]:
            gid = int(row["id"])
            if not 10_000 <= gid < 30_000:
                continue
            up = ((row.get("rateUp") or {}).get("fiveStar") or {}).get("entries") or []
            if not up:
                continue
            banner = {
                "id": gid, "name": row["name"], "start": row["startTime"], "end": row["endTime"],
                "up_ids": sorted({int(entry["id"]) for entry in up}),
            }
            if gid in live and live[gid] != banner:
                raise ValueError(f"banner ID occurs in more than one period: {gid}")
            if gid in banners and banners[gid]["start"][:10] != banner["start"][:10]:
                raise ValueError(f"previous banner start date changed; review {gid} before publishing")
            live[gid] = banner
    if not live:
        raise ValueError("upstream did not return usable banners")
    banners.update(live)


def check_shared_banner_history(cn: dict[int, dict]) -> None:
    def rules(banners):
        return {gid: (row["start"], row["end"], row["up_ids"]) for gid, row in banners.items()}

    with ThreadPoolExecutor(max_workers=2) as workers:
        for lang, source in zip(("jp", "tw"), workers.map(lambda lang: read_json("banners", lang), ("jp", "tw"))):
            other: dict[int, dict] = {}
            enroll_banners(source, other)
            if rules(cn) != rules(other):
                raise ValueError(f"{lang} banner history differs from cn; review before publishing")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--refresh-image", metavar="ID", type=int, action="append", default=[],
                        help="Replace a specific existing image with its upstream original (repeatable).")
    args = parser.parse_args()
    manifest_path = ASSETS / MANIFEST_NAME
    old_data = json.loads(manifest_path.read_bytes()) if manifest_path.is_file() else {}
    items = {entry["id"]: entry for entry in old_data.get("items", [])}
    banners = {entry["id"]: entry for entry in old_data.get("banners", [])}
    old_item_ids, old_banner_ids = set(items), set(banners)
    refresh = set(args.refresh_image)
    downloaded: dict[Path, bytes] = {}
    for endpoint, kind, rarity_key in (("characters", "traveler", "grade"), ("discs", "disc", "star")):
        source = read_json(endpoint)
        if not isinstance(source, list) or not source:
            raise ValueError(f"empty upstream catalog: {endpoint}")
        for row in source:
            item_id = int(row["id"])
            if kind == "traveler" and item_id in EXCLUDED_TRAVELERS:
                continue
            rarity = int(row[rarity_key])
            entry = {"id": item_id, "name": row["name"], "kind": kind, "rarity": rarity}
            path = ASSETS / ASSET_FOLDERS[kind] / f"{item_id}.png"
            if path.is_file() and item_id not in refresh:
                entry["sha256"] = image_hash(path.read_bytes())
            elif rarity == 5 or item_id in refresh:
                candidates = (row.get("icon"), row.get("portrait")) if kind == "traveler" else (row.get("base"), row.get("icon"))
                past_error = None
                for candidate in dict.fromkeys(candidates):
                    if not isinstance(candidate, str) or not candidate.startswith("/stella/assets/"):
                        continue
                    try:
                        data = read_source("https://api.ennead.cc" + quote(candidate, safe="/"), MAX_IMAGE_BYTES)
                        entry["sha256"] = image_hash(data)
                        downloaded[path] = data
                        refresh.discard(item_id)
                        break
                    except (OSError, ValueError) as error:
                        past_error = error
                else:
                    raise ValueError(f"no valid image for {item_id} {entry['name']}") from past_error
            items[item_id] = entry
    if refresh:
        raise ValueError(f"requested images missing from the upstream catalog: {sorted(refresh)}")
    current: dict[int, dict] = {}
    enroll_banners(read_json("banners"), current)
    check_shared_banner_history(current)
    for gid, banner in current.items():
        if gid in banners and banners[gid]["start"][:10] != banner["start"][:10]:
            raise ValueError(f"previous banner start date changed; review {gid} before publishing")
    banners.update(current)
    payload = {"schema": 1, "revision": old_data.get("revision", 1),
               "items": [items[i] for i in sorted(items)], "banners": [banners[i] for i in sorted(banners)]}
    if payload == old_data:
        print("Resource pack is already up to date.")
        return 0
    if old_data:
        payload["revision"] += 1
    data = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    parse_pack(data)
    for path, image in downloaded.items():
        _atomic_write(path, image)
    _atomic_write(manifest_path, data)
    print(f"Revision {payload['revision']}: {len(items)} items, {len(banners)} banner periods, {len(downloaded)} images written")
    for item_id in sorted(set(items) - old_item_ids):
        item = items[item_id]
        if item["rarity"] == 5:
            print(f"  * {item_id}: {item['name']}")
    for gid in sorted(set(banners) - old_banner_ids):
        banner = banners[gid]
        print(f"  + {gid}: {banner['name']} ({banner['start'][:10]})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
