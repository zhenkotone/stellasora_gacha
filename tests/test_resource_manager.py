import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from stellasora_toolkit.catalog import gacha_item_name, is_five_star_item, use_resource_items
from stellasora_toolkit.gacha_display import build_spark_rewards
from stellasora_toolkit.gacha_stats import build_category_stat
from stellasora_toolkit.gui import OFFICIAL_LIMITED_POOL_INFO, StellaSoraApp
from stellasora_toolkit.resource_manager import MANIFEST_NAME, ResourceStore, _safe_asset_path, image_hash, parse_pack


MANIFEST_URL = "https://example.test/assets/gacha_resources.json"
IMAGE_URL = "https://example.test/assets/discs/214057.png"


def png(color):
    output = io.BytesIO()
    Image.new("RGB", (16, 16), color).save(output, format="PNG")
    return output.getvalue()


def manifest(revision, image=None, *, include_banners=False):
    item = {"id": 214057, "name": "Disc", "kind": "disc", "rarity": 5}
    if image is not None:
        item["sha256"] = image_hash(image)
    items = [
        item,
        {"id": 121, "name": "Kaede", "kind": "traveler", "rarity": 5},
        {"id": 163, "name": "Four", "kind": "traveler", "rarity": 4},
        {"id": 215008, "name": "New disc", "kind": "disc", "rarity": 5},
    ]
    banners = [
        {"id": 10121, "name": "Kaede banner", "start": "2026-12-04T12:00:00+08:00",
         "end": "2026-12-22T10:59:59+08:00", "up_ids": [121]},
        {"id": 20121, "name": "Disc banner", "start": "2026-12-04T12:00:00+08:00",
         "end": "2026-12-22T10:59:59+08:00", "up_ids": [214057, 215008]},
    ] if include_banners else []
    return json.dumps({"schema": 1, "revision": revision, "items": items, "banners": banners}).encode()


class ResourceManagerTests(unittest.TestCase):
    def test_asset_path_stays_inside_root(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.assertEqual(_safe_asset_path(root, "travelers/133.png"), (root / "travelers/133.png").resolve())

    def test_asset_path_rejects_traversal_and_non_png(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with self.assertRaises(ValueError):
                _safe_asset_path(root, "../secret.png")
            with self.assertRaises(ValueError):
                _safe_asset_path(root, "travelers/133.jpg")

    def test_new_manifest_replaces_old_image_and_does_not_redownload_on_restart(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            bundle = root / "assets"
            old_image, new_image = png("blue"), png("red")
            (bundle / "discs").mkdir(parents=True)
            (bundle / "discs/214057.png").write_bytes(old_image)
            (bundle / MANIFEST_NAME).write_bytes(manifest(1, old_image))
            store = ResourceStore(bundle, root / "cache")
            feeds = {MANIFEST_URL: manifest(2, new_image), IMAGE_URL: new_image}
            self.assertEqual(store.load().revision, 1)
            with patch("stellasora_toolkit.resource_manager._read_url", side_effect=lambda url, _limit: feeds[url]) as remote:
                pack = store.sync(MANIFEST_URL)
            self.assertEqual(remote.call_count, 2)
            self.assertEqual(pack.revision, 2)
            self.assertEqual(store.avatar_path(pack, 214057, "disc").read_bytes(), new_image)
            self.assertEqual((bundle / "discs/214057.png").read_bytes(), old_image)
            self.assertEqual(store.load(), pack)
            with patch("stellasora_toolkit.resource_manager._read_url", return_value=feeds[MANIFEST_URL]) as remote:
                self.assertIsNone(store.sync(MANIFEST_URL))
                remote.assert_called_once()

    def test_failed_sync_preserves_cache_and_older_revision_cannot_replace_it(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            store = ResourceStore(root / "assets", root / "cache")
            store.cache.mkdir()
            store.cache_manifest.write_bytes(manifest(2))
            cases = (
                (OSError("offline"), OSError),
                (b'{"schema":2}', ValueError),
                (manifest(1), None),
            )
            for result, error in cases:
                with self.subTest(result=result):
                    with patch("stellasora_toolkit.resource_manager._read_url",
                               side_effect=[result]):
                        if error is None:
                            self.assertIsNone(store.sync(MANIFEST_URL))
                        else:
                            with self.assertRaises(error):
                                store.sync(MANIFEST_URL)
                    self.assertEqual(store.load().revision, 2)
            with patch("stellasora_toolkit.resource_manager._read_url",
                       side_effect=[manifest(3, png("red")), png("blue")]):
                with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                    store.sync(MANIFEST_URL)
            self.assertEqual(store.load().revision, 2)

    def test_banner_metadata_drives_up_by_id_and_spark_by_exact_time(self):
        pack = parse_pack(manifest(1, include_banners=True))
        use_resource_items(pack.items)
        self.addCleanup(use_resource_items, {})
        self.assertEqual(gacha_item_name(121), "Kaede")
        self.assertFalse(is_five_star_item(163))
        self.assertTrue(is_five_star_item(215008))
        self.assertIsNone(StellaSoraApp._up_result(11121, 121, pack))
        for item_id in (214057, 215008):
            self.assertTrue(StellaSoraApp._is_up_item(20121, item_id, pack))
        self.assertFalse(StellaSoraApp._is_up_item(20121, 214001, pack))
        timestamp = int(pack.banners[10121].starts_at.timestamp())
        groups = [{"Gid": 10121, "Time": timestamp - 1, "Ids": [211001] * 120}]
        self.assertFalse(build_spark_rewards(groups, {}, pack.banners))
        groups[0]["Time"] += 1
        self.assertEqual(build_spark_rewards(groups, {}, pack.banners)[10121].item_id, 121)
        stats = build_category_stat(
            [{"Gid": 11121, "Time": timestamp, "Ids": [121, 211001]}],
            is_up=lambda gid, item_id: StellaSoraApp._is_up_item(gid, item_id, pack),
        )
        self.assertEqual(stats.current_pity, 2)

    def test_bundled_pack_covers_previous_and_current_banners_and_matching_images(self):
        root = Path(__file__).resolve().parents[1] / "assets"
        pack = parse_pack((root / MANIFEST_NAME).read_bytes())
        self.assertFalse(set(OFFICIAL_LIMITED_POOL_INFO) - set(pack.banners))
        for gid, expected_up in ((10161, 161), (20161, 214068), (10121, 121),
                                (20121, 214070), (11114, 114), (21114, 214029)):
            self.assertEqual(pack.banners[gid].up_ids, (expected_up,))
        self.assertNotIn(1001, pack.banners)
        for item_id, item in pack.items.items():
            if item.rarity == 5:
                self.assertEqual(image_hash((root / item.asset_path(item_id)).read_bytes()), item.sha256)


if __name__ == "__main__":
    unittest.main()
