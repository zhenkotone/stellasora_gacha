from __future__ import annotations

import hashlib
import io
import json
import os
import re
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin
from urllib.request import Request, urlopen

from PIL import Image

from .app_updater import UPDATE_SOURCE


MANIFEST_NAME = "gacha_resources.json"
RESOURCE_MANIFEST_URLS = {
    "github": f"https://raw.githubusercontent.com/zhenkotone/stellasora_gacha/main/assets/{MANIFEST_NAME}",
    "gitee": f"https://gitee.com/zhen-z/stellasora_gacha/raw/master/assets/{MANIFEST_NAME}",
}
DEFAULT_MANIFEST_URL = RESOURCE_MANIFEST_URLS.get(UPDATE_SOURCE, RESOURCE_MANIFEST_URLS["gitee"])
ASSET_FOLDERS = {"traveler": "travelers", "disc": "discs"}
MAX_MANIFEST_BYTES = 512 * 1024
MAX_IMAGE_BYTES = 4 * 1024 * 1024


@dataclass(frozen=True)
class ResourceItem:
    kind: str
    name: str
    rarity: int
    sha256: str | None

    def asset_path(self, item_id: int) -> str:
        return f"{ASSET_FOLDERS[self.kind]}/{item_id}.png"


@dataclass(frozen=True)
class Banner:
    name: str
    starts_at: datetime
    ends_at: datetime
    up_ids: tuple[int, ...]


@dataclass(frozen=True)
class ResourcePack:
    revision: int
    items: dict[int, ResourceItem]
    banners: dict[int, Banner]


EMPTY_PACK = ResourcePack(0, {}, {})


def _int(value: object, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ValueError("invalid resource number")
    return value


def _name(value: object) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 120 or not value.isprintable():
        raise ValueError("invalid resource name")
    return value


def parse_pack(data: bytes) -> ResourcePack:
    if len(data) > MAX_MANIFEST_BYTES:
        raise ValueError("resource manifest too large")
    payload = json.loads(data)
    if not isinstance(payload, dict) or type(payload.get("schema")) is not int or payload["schema"] != 1:
        raise ValueError("unsupported resource schema")
    items: dict[int, ResourceItem] = {}
    banners: dict[int, Banner] = {}
    revision = _int(payload.get("revision"), 1, 2_147_483_647)
    if not isinstance(payload.get("items"), list) or not payload["items"] or not isinstance(payload.get("banners"), list):
        raise ValueError("invalid resource lists")
    for row in payload["items"]:
        if not isinstance(row, dict):
            raise ValueError("invalid resource item")
        item_id = _int(row.get("id"), 1, 999_999)
        kind = row.get("kind")
        digest = row.get("sha256")
        if item_id in items or not isinstance(kind, str) or kind not in ASSET_FOLDERS:
            raise ValueError("invalid resource item type or duplicate ID")
        if digest is not None and (not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)):
            raise ValueError("invalid resource checksum")
        items[item_id] = ResourceItem(kind, _name(row.get("name")), _int(row.get("rarity"), 1, 5), digest)
    for row in payload["banners"]:
        if not isinstance(row, dict) or not isinstance(row.get("up_ids"), list):
            raise ValueError("invalid banner")
        gid = _int(row.get("id"), 10_000, 29_999)
        start = datetime.fromisoformat(_name(row.get("start")))
        end = datetime.fromisoformat(_name(row.get("end")))
        up_ids = tuple(_int(value, 1, 999_999) for value in row["up_ids"])
        kind = "traveler" if gid < 20_000 else "disc"
        if gid in banners or start.utcoffset() is None or end.utcoffset() is None or start >= end:
            raise ValueError("invalid banner period or duplicate ID")
        if len(set(up_ids)) != len(up_ids) or any(
            uid not in items or items[uid].kind != kind or items[uid].rarity != 5 for uid in up_ids
        ):
            raise ValueError(f"invalid banner UP IDs: {gid}")
        banners[gid] = Banner(_name(row.get("name")), start, end, up_ids)
    return ResourcePack(revision, items, banners)


def _safe_asset_path(root: Path, relative_path: str) -> Path:
    path = Path(relative_path)
    if path.is_absolute() or ".." in path.parts or path.suffix.lower() != ".png":
        raise ValueError(f"invalid resource path: {relative_path}")
    if root.resolve() not in (root / path).resolve().parents:
        raise ValueError(f"resource path escapes asset directory: {relative_path}")
    return root / path


def image_hash(data: bytes) -> str:
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError("resource image too large")
    with Image.open(io.BytesIO(data), formats=["PNG"]) as image:
        if not 1 <= min(image.size) <= max(image.size) <= 2048:
            raise ValueError("invalid resource image size")
        image.verify()
    return hashlib.sha256(data).hexdigest()


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, suffix=".part")
    temp = Path(name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _read_url(url: str, limit: int) -> bytes:
    request = Request(url, headers={"User-Agent": "StellaSoraToolkit/1.0"})
    with urlopen(request, timeout=8) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("resource download too large")
    return data


def _manifest(path: Path) -> ResourcePack:
    try:
        with path.open("rb") as handle:
            return parse_pack(handle.read(MAX_MANIFEST_BYTES + 1))
    except (OSError, ValueError):
        return EMPTY_PACK


class ResourceStore:
    def __init__(self, bundled: Path, cache: Path):
        self.bundled = bundled
        self.cache = cache
        self.cache_manifest = cache / MANIFEST_NAME

    def load(self) -> ResourcePack:
        bundled = _manifest(self.bundled / MANIFEST_NAME)
        cached = _manifest(self.cache_manifest)
        return cached if cached.revision > bundled.revision else bundled

    def avatar_path(self, pack: ResourcePack, item_id: int, kind: str) -> Path | None:
        item = pack.items.get(item_id)
        if item is None or item.kind != kind or item.sha256 is None:
            return None
        name = self.cache / f"{item.sha256}.png"
        return name if name.is_file() else self.bundled / item.asset_path(item_id)

    def sync(self, url: str = DEFAULT_MANIFEST_URL) -> ResourcePack | None:
        data = _read_url(url, MAX_MANIFEST_BYTES)
        pack = parse_pack(data)
        active = self.load()
        if pack.revision < active.revision or (pack.revision == active.revision and pack != active):
            return None

        def ensure_image(entry: tuple[int, ResourceItem]) -> bool:
            item_id, item = entry
            if item.sha256 is None:
                return False
            relative = item.asset_path(item_id)
            target = self.cache / f"{item.sha256}.png"
            target_exists = target.is_file()
            for existing in (target, self.bundled / relative):
                if existing.is_file():
                    with existing.open("rb") as handle:
                        cached_bytes = handle.read(MAX_IMAGE_BYTES + 1)
                    if hashlib.sha256(cached_bytes).hexdigest() == item.sha256:
                        if existing != target and target_exists:
                            _atomic_write(target, cached_bytes)
                            return True
                        return False
            image = _read_url(urljoin(url, relative), MAX_IMAGE_BYTES)
            if image_hash(image) != item.sha256:
                raise ValueError(f"resource checksum mismatch: {relative}")
            _atomic_write(target, image)
            return True

        changed = sum(ensure_image(entry) for entry in pack.items.items())
        latest = self.load()
        if pack.revision > latest.revision:
            _atomic_write(self.cache_manifest, data)
            return pack
        return pack if changed and pack == latest else None
