#!/usr/bin/env python3
"""Offline contract tests; no network or GitHub Actions required."""
import unittest
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import autocatalog as ac


def example_catalog():
    dolls = [{"canonicalId": f"legacy:{n}", "name": f"Doll {n}", "seriesCode": "legacy"}
             for n in range(713)]
    return {
        "dolls": dolls,
        "collections": [{"officialCode": "GM-COL-MUSIC-FESTIVAL"}, {"officialCode": "GM-COL-HELLO-KITTY"}],
        "series": [{"officialCode": "GM-SER-MUSIC-FESTIVAL-OMG"},
                   {"officialCode": "GM-SER-HELLO-KITTY-OMG"}],
    }


def product(title, handle="lol-tyla", product_id="42", verified=True):
    return {"title": title, "handle": handle, "productId": product_id,
            "url": "https://shop.mgae.com/products/" + handle,
            "feedVerified": verified, "sku": "249641",
            "image": "https://shop.mgae.com/cdn/shop/files/tyla-doll.png"}


class AutoCatalogTest(unittest.TestCase):
    def test_named_official_omg_doll_is_new(self):
        catalog = example_catalog()
        p = product("LOL Surprise OMG Music Festival Featuring Tyla – Fashion Doll with Collectible Poster")
        added, review = ac.reconcile([p], catalog)
        self.assertEqual(len(added), 1)
        self.assertEqual(added[0]["name"], "Tyla")
        self.assertIsNone(added[0]["officialCode"])
        self.assertEqual(added[0]["canonicalId"], "mga:product:42")
        self.assertEqual(review[0]["status"], "automatic")
        self.assertEqual(len(catalog["dolls"]), 713)

    def test_hello_kitty_individual(self):
        p = product("LOL Surprise OMG Loves Hello Kitty® & Friends - Kuromi™", "lol-kuromi", "843")
        added, _ = ac.reconcile([p], example_catalog())
        self.assertEqual(added[0]["name"], "Kuromi")
        self.assertEqual(added[0]["seriesCode"], "GM-SER-HELLO-KITTY-OMG")

    def test_no_duplicate_name_in_series(self):
        catalog = example_catalog()
        catalog["dolls"][0].update({"name": "Tyla", "seriesCode": "GM-SER-MUSIC-FESTIVAL-OMG"})
        added, review = ac.reconcile(
            [product("LOL Surprise OMG Music Festival Featuring Tyla – Fashion Doll")], catalog
        )
        self.assertFalse(added)
        self.assertEqual(review[0]["status"], "existing")

    def test_group_pack_requires_review(self):
        p = product("LOL Surprise Loves Dr. Seuss Tots", "lol-dr-seuss", "124")
        added, review = ac.reconcile([p], example_catalog())
        self.assertFalse(added)
        self.assertEqual(review[0]["status"], "review_required")

    def test_html_fallback_never_auto_publishes(self):
        p = product("LOL Surprise OMG Music Festival Featuring Tyla – Fashion Doll", verified=False)
        added, review = ac.reconcile([p], example_catalog())
        self.assertFalse(added)
        self.assertEqual(review[0]["status"], "review_required")

    def test_prevent_unofficial_image_and_duplicate_identity(self):
        self.assertEqual(ac.safe_image("https://evil.example/cdn/shop/doll.jpg"), "")
        self.assertEqual(ac.safe_image("https://shop.mgae.com/cdn/shop/files/MGA-logo.png"), "")
        catalog = example_catalog()
        catalog["dolls"][0]["canonicalId"] = catalog["dolls"][1]["canonicalId"]
        with self.assertRaises(ValueError):
            ac.reconcile([], catalog)

    def test_version_increment(self):
        self.assertEqual(ac.next_version("5.3.6-global-final"), "5.3.7-global-auto")
        self.assertEqual(ac.next_version("5.3.9-global-auto"), "5.3.10-global-auto")

    def test_official_feed_and_deduplicated_collections(self):
        import json
        def fake_get(url):
            if "products.json" in url:
                if "page=1" in url:
                    return json.dumps({"products": [{"id": 42, "handle": "lol-tyla",
                        "title": "LOL Surprise OMG Music Festival Featuring Tyla – Fashion Doll",
                        "variants": [{"sku": "123"}], "images": []}]}).encode()
                return b'{"products":[]}'
            raise AssertionError("Unexpected source " + url)
        found = ac.fetch_products(fake_get)
        self.assertEqual(len(found), 1)
        self.assertTrue(found[0]["feedVerified"])

    def test_discover_dr_seuss_new_collection_without_inventing_dolls(self):
        catalog = example_catalog()
        p = product("LOL Surprise Loves Dr. Seuss™ Tots", "lol-dr-seuss-tots", "200")
        collections, series, evidence = ac.discover_groups([p], catalog)
        self.assertEqual(len(collections), 1)
        self.assertEqual(len(series), 1)
        self.assertEqual(collections[0]["officialCode"], "AUTO-COL-DR-SEUSS")
        self.assertEqual(series[0]["collectionCode"], "AUTO-COL-DR-SEUSS")
        self.assertEqual(series[0]["officialCode"], "AUTO-SER-DR-SEUSS-TOTS")
        self.assertEqual(len(catalog["dolls"]), 713)
        self.assertEqual(evidence[0]["family"], "TOTS")

    def test_existing_harry_potter_collection_and_series_not_duplicated(self):
        catalog = example_catalog()
        catalog["collections"].append({"officialCode": "GM-COL-HARRY-POTTER", "name": "GM-COL-HARRY-POTTER"})
        catalog["series"].append({"officialCode": "GM-SER-HARRY-POTTER-TOTS", "name": "GM-SER-HARRY-POTTER-TOTS"})
        p = product("LOL Surprise Loves Harry Potter Tots", "lol-hp-tots", "111")
        collections, series, _ = ac.discover_groups([p], catalog)
        self.assertEqual(collections, [])
        self.assertEqual(series, [])

    def test_music_festival_headliners_is_new_series_not_duplicate_collection(self):
        catalog = example_catalog()
        catalog["series"].append({"officialCode": "GM-SER-MUSIC-FESTIVAL-TOTS", "name": "GM-SER-MUSIC-FESTIVAL-TOTS"})
        p = product("LOL Surprise Music Festival Headliners Tots – Global Music Artist Dolls",
                    "lol-music-headliners", "123")
        collections, series, _ = ac.discover_groups([p], catalog)
        self.assertEqual(collections, [])
        self.assertEqual(len(series), 1)
        self.assertEqual(series[0]["collectionCode"], "GM-COL-MUSIC-FESTIVAL")

    def test_source_fallback_cannot_create_group(self):
        p = product("LOL Surprise Loves Dr. Seuss™ Tots", verified=False)
        collections, series, _ = ac.discover_groups([p], example_catalog())
        self.assertEqual(collections, [])
        self.assertEqual(series, [])

    def test_category_only_release_keeps_713_original_identifiers(self):
        import json
        import tempfile
        from pathlib import Path
        from zipfile import ZipFile
        original_root = ac.ROOT
        catalog = example_catalog()
        for field in ("accessories", "dollAccessories", "relations", "tags", "dollTags", "replaceImages"):
            catalog[field] = []
        product_row = product("LOL Surprise Loves Dr. Seuss™ Tots", "lol-dr-seuss-tots", "200")
        collections, series, _ = ac.discover_groups([product_row], catalog)
        identities = [d["canonicalId"] for d in catalog["dolls"]]
        with tempfile.TemporaryDirectory() as tmp:
            try:
                ac.ROOT = Path(tmp)
                version = ac.publish(catalog, {"catalogVersion": "5.3.6-global-final"},
                                     [], collections, series)
                self.assertEqual(version, "5.3.7-global-auto")
                manifest = json.loads((Path(tmp) / "manifest.json").read_text(encoding="utf-8"))
                self.assertEqual(manifest["recordCount"], 713)
                self.assertEqual(manifest["newRecords"], 0)
                self.assertEqual(manifest["newCollections"], 1)
                self.assertEqual(manifest["newSeries"], 1)
                with ZipFile(Path(tmp) / manifest["packageFile"]) as zf:
                    payload = json.loads(zf.read("catalog.json").decode("utf-8"))
                self.assertEqual([d["canonicalId"] for d in payload["dolls"]], identities)
                self.assertEqual(len(payload["collections"]), len(catalog["collections"]) + 1)
                self.assertEqual(len(payload["series"]), len(catalog["series"]) + 1)
            finally:
                ac.ROOT = original_root

    def test_no_data_means_no_release(self):
        self.assertEqual(ac.publish(example_catalog(), {"catalogVersion": "5.3.6-global-final"}, []), "")

    def test_packshot_is_not_assumed_individual_portrait(self):
        p = product("LOL Surprise OMG Music Festival Featuring Tyla – Fashion Doll")
        p["image"] = "https://shop.mgae.com/cdn/shop/files/249719-packaging.jpg"
        dolls, _ = ac.reconcile([p], example_catalog())
        self.assertEqual(len(dolls), 1)
        self.assertEqual(dolls[0]["officialImage"], "")
        self.assertTrue(dolls[0]["metadata"]["productImageCandidate"].startswith("https://"))

    def test_named_official_individual_image_is_permitted(self):
        self.assertEqual(
            ac.verified_individual_image(
                "https://shop.mgae.com/cdn/shop/files/Kuromi_doll_front.png",
                "Kuromi",
            ),
            "https://shop.mgae.com/cdn/shop/files/Kuromi_doll_front.png",
        )
        self.assertEqual(
            ac.verified_individual_image(
                "https://shop.mgae.com/cdn/shop/files/MGA_logo.png",
                "Kuromi",
            ),
            "",
        )

    def test_unknown_product_redirect_is_never_accepted(self):
        from unittest.mock import patch
        class Response:
            def __enter__(self): return self
            def __exit__(self, exc_type, exc, tb): return None
            def geturl(self): return "https://untrusted.example/not-mga"
            def read(self, n): return b'{"products":[]}'
        with patch.object(ac, "urlopen", return_value=Response()):
            with self.assertRaises(ValueError):
                ac.get_bytes("https://shop.mgae.com/collections/new-series/products.json")

    def test_dedupe_new_groups_across_repeat_product_titles(self):
        p1 = product("LOL Surprise Loves Dr. Seuss™ Tots", "lol-dr-seuss-tots", "200")
        p2 = product("LOL Surprise Loves Dr. Seuss Tots", "lol-dr-seuss-new-box", "201")
        collections, series, _ = ac.discover_groups([p1, p2], example_catalog())
        self.assertEqual(len(collections), 1)
        self.assertEqual(len(series), 1)

    def test_known_character_aliases_reuse_original_collections(self):
        catalog = example_catalog()
        catalog["collections"].extend([
            {"officialCode": "GM-COL-SPONGEBOB", "name": "GM-COL-SPONGEBOB"},
            {"officialCode": "GM-COL-POWERPUFF", "name": "GM-COL-POWERPUFF"},
        ])
        catalog["series"].extend([
            {"officialCode": "GM-SER-SPONGEBOB-TOTS", "name": "GM-SER-SPONGEBOB-TOTS"},
            {"officialCode": "GM-SER-POWERPUFF-OMG", "name": "GM-SER-POWERPUFF-OMG"},
        ])
        products = [
            product("LOL Surprise Loves SpongeBob SquarePants Tots", "lol-sponge", "991"),
            product("LOL Surprise Loves Powerpuff Girls Tots", "lol-powerpuff", "992"),
        ]
        new_collections, new_series, evidence = ac.discover_groups(products, catalog)
        self.assertEqual(new_collections, [])
        self.assertEqual([s["officialCode"] for s in new_series],
                         ["AUTO-SER-POWERPUFF-TOTS"])
        self.assertEqual([e["collectionCode"] for e in evidence],
                         ["GM-COL-SPONGEBOB", "GM-COL-POWERPUFF"])

    def test_magic_flyers_tots_reuses_existing_generic_series(self):
        catalog = example_catalog()
        catalog["collections"].append({"officialCode": "GM-COL-MAGIC-FLYERS-FAIRIES"})
        catalog["series"].append({"officialCode": "GM-SER-MAGIC-FLYERS-FAIRIES"})
        product_row = product("LOL Surprise Magic Flyers Fairies Tots", "lol-flyers", "993")
        new_collections, new_series, _ = ac.discover_groups([product_row], catalog)
        self.assertEqual(new_collections, [])
        self.assertEqual(new_series, [])

    def test_zero_products_fails_closed(self):
        with self.assertRaises(RuntimeError):
            ac.fetch_products(lambda url: b'{"products":[]}')


if __name__ == "__main__":
    unittest.main()
