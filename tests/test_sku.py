"""Offline classification examples from Classic Android 7.18.0."""

import unittest

from roombapy_cloud.sku import SkuType, classify_sku, resolve_asset_sku


class SkuClassification(unittest.TestCase):
    def test_android_sku_utils_defaults(self):
        for sku, expected in {
            "R980020": SkuType.EL_PASO,
            "B240080": SkuType.ALTADENA,
            "i710020": SkuType.LEWIS,
            "i310020": SkuType.DAREDEVIL,
            "i115020": SkuType.EVA,
            "m610820": SkuType.SAN_MARINO,
            "s915820": SkuType.SOHO,
            "j715020": SkuType.SAPPHIRE,
            "j915020": SkuType.RUBY,
            "t721820": SkuType.WICHITA,
            "R111840": SkuType.ATLANTIS,
            "Y014020": SkuType.CONGO_COMBO,
            "Q012020": SkuType.CONGO_VACUUM,
            "4816446": SkuType.LAPIS,
            "4826446": SkuType.AURORA,
            "4836446": SkuType.BOULDER,
            "a211620": SkuType.AIRBENDER_LITE,
            "p111620": SkuType.AIRBENDER_PRO,
        }.items():
            with self.subTest(sku=sku):
                self.assertIs(classify_sku(sku), expected)

    def test_retail_and_fixture_skus(self):
        for sku, expected in {
            "R960020": SkuType.LAREDO,
            "R970080": SkuType.LAREDO,
            "R890020": SkuType.HERTZ,
            "i110020": SkuType.EVA,
            "i210020": SkuType.EVA,
            "x010020": SkuType.STINGRAY,
            "X085020": SkuType.STINGRAY,
            "Q052020": SkuType.CONGO_VACUUM,
            "Y054020": SkuType.CONGO_COMBO,
        }.items():
            with self.subTest(sku=sku):
                self.assertIs(classify_sku(sku), expected)

    def test_prefix_boundaries(self):
        # Constructed examples from the ARM64 predicates.
        for sku, expected in {
            "R96": SkuType.LAREDO,
            "r97": SkuType.LAREDO,
            "r69": SkuType.MARCONI,
            "R89": SkuType.HERTZ,
            "R67": SkuType.NINGBO,
            "e5": SkuType.AERO,
            "E6": SkuType.AERO,
            "i5": SkuType.DAREDEVIL,
            "I6": SkuType.LEWIS,
            "i8": SkuType.LEWIS,
            "Q5": SkuType.SAPPHIRE,
            "q8": SkuType.SAPPHIRE,
            "c3": SkuType.ELEKTRA,
            "C7": SkuType.STINGRAY,
            "c9": SkuType.STINGRAY,
        }.items():
            with self.subTest(sku=sku):
                self.assertIs(classify_sku(sku), expected)

    def test_exact_matches(self):
        for sku in ("xSt0020", "Y115020", "y155020", "Y110020"):
            with self.subTest(sku=sku):
                self.assertIs(classify_sku(sku), SkuType.STINGRAY)
                self.assertIs(classify_sku(sku + "0"), SkuType.UNKNOWN)
        for sku in ("000000", "0000000"):
            self.assertIs(classify_sku(sku), SkuType.ATLANTIS)

    def test_unrecognized_inputs(self):
        for sku in ("", "00000", "00000000", " j715020", "İ6", "Q9", "Y115"):
            with self.subTest(sku=sku):
                self.assertIs(classify_sku(sku), SkuType.UNKNOWN)


class AssetSkuResolution(unittest.TestCase):
    def test_sold_as_lookup_order(self):
        # Constructed conflicts for AssetSkuUseCaseImpl.fetchAssetSku.
        for shadow, entitlement, asset, expected in (
            ("i710020", "i310020", "i115020", "i710020"),
            (None, "i310020", "i115020", "i310020"),
            (None, None, "i115020", "i115020"),
            (None, None, None, None),
            ("unrecognized", "i310020", "i115020", "unrecognized"),
            ("", "i310020", "i115020", ""),
        ):
            with self.subTest(
                shadow=shadow, entitlement=entitlement, asset=asset
            ):
                selected = resolve_asset_sku(
                    shadow_sold_as=shadow,
                    entitlement_sold_as=entitlement,
                    asset_sku=asset,
                )
                self.assertEqual(selected, expected)
