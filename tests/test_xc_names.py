import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from build import metadata
from collectors import xenocanto
from collectors import _common
from collectors._common import _with_manual_aliases

DOLPHIN = "Stenella frontalis"
BOVID = "Bos frontalis"
DOLPHIN_RECORD = {"taxon_group": "Mammalia", "scientific_name_aliases": []}
GENUS_GROUPS = {"Stenella": {"Mammalia"}, "Bos": {"Mammalia"}}


class XenoCantoNameTests(unittest.TestCase):
    def test_reviewed_rejections_require_source_and_unique_pair(self):
        header = "scientific_name,alias,source,notes\n"
        row = DOLPHIN + "," + BOVID + ",https://example.invalid,reviewed\n"
        for content in (header + row + row, header + DOLPHIN + "," + BOVID + ",,missing source\n"):
            with self.subTest(content=content), TemporaryDirectory() as folder:
                candidate = Path(folder) / "rejections.csv"
                candidate.write_text(content, encoding="utf-8")
                with patch.object(_common, "REJECTED_ALIASES_FILE", candidate):
                    _common.load_rejected_species_aliases.cache_clear()
                    try:
                        with self.assertRaises(ValueError):
                            _common.load_rejected_species_aliases()
                    finally:
                        _common.load_rejected_species_aliases.cache_clear()

    def test_reported_wrong_name_rejected_even_if_same_epithet_or_cached_alias(self):
        for method in ("", "epithet_unique", "wikidata", "synonym", "english", "direct"):
            for aliases in ([], [BOVID]):
                entry = {**DOLPHIN_RECORD, "scientific_name_aliases": aliases}
                owners = {BOVID: {DOLPHIN}} if aliases else {}
                with self.subTest(method=method, aliases=aliases, stage="collector"):
                    self.assertTrue(xenocanto._is_foreign_name(
                        DOLPHIN, BOVID, entry, owners, method))
                with self.subTest(method=method, aliases=aliases, stage="build"):
                    self.assertEqual(metadata._validated_xc_name(
                        DOLPHIN, entry, BOVID, owners, GENUS_GROUPS, method), "")

    def test_canonical_and_legitimate_genus_transfer_are_unchanged(self):
        self.assertFalse(xenocanto._is_foreign_name(
            DOLPHIN, DOLPHIN, DOLPHIN_RECORD, {}, "direct"))
        self.assertEqual(metadata._validated_xc_name(
            DOLPHIN, DOLPHIN_RECORD, DOLPHIN, {}, GENUS_GROUPS, "direct"), DOLPHIN)
        bird = "Dryobates pubescens"
        alias = "Picoides pubescens"
        entry = {"taxon_group": "Aves", "scientific_name_aliases": [alias]}
        owners = {alias: {bird}}
        self.assertFalse(xenocanto._is_foreign_name(bird, alias, entry, owners, "synonym"))
        self.assertEqual(metadata._validated_xc_name(
            bird, entry, alias, owners, {"Picoides": {"Aves"}}, "synonym"), alias)
        self.assertFalse(xenocanto._is_foreign_name(
            bird, alias, {"taxon_group": "Aves"}, {}, "epithet_unique"))
        self.assertEqual(metadata._validated_xc_name(
            bird, {"taxon_group": "Aves"}, alias, {}, {}, "epithet_unique"), alias)
        self.assertFalse(xenocanto._is_foreign_name(
            BOVID, BOVID, DOLPHIN_RECORD, {}, "direct"))
        old_dolphin_name = "Delphinus frontalis"
        self.assertEqual(metadata._validated_xc_name(
            DOLPHIN, DOLPHIN_RECORD, old_dolphin_name, {}, {}, "epithet_unique"),
            old_dolphin_name)
        self.assertFalse(xenocanto._is_foreign_name(
            DOLPHIN, old_dolphin_name, DOLPHIN_RECORD, {}, "epithet_unique"))

    def test_wrong_legacy_alias_removed_before_trusted_lookups(self):
        entry = {**DOLPHIN_RECORD, "scientific_name_aliases": [BOVID, "Stenella plagiodon"]}
        merged = _with_manual_aliases(DOLPHIN, entry, {})
        self.assertEqual(merged["scientific_name_aliases"], ["Stenella plagiodon"])
        self.assertEqual(entry["scientific_name_aliases"], [BOVID, "Stenella plagiodon"])
        self.assertEqual(metadata._own_aliases(DOLPHIN, {}, [BOVID, "Stenella plagiodon"]),
                         ["Stenella plagiodon"])
        self.assertEqual(_with_manual_aliases(
            DOLPHIN, {"scientific_name_aliases": None}, {})["scientific_name_aliases"], [])

    def test_full_taxonomy_build_rejects_bad_source_and_cached_xc_alias(self):
        inat = {
            DOLPHIN: {**DOLPHIN_RECORD, "inat_id": 41503,
                      "preferred_common_name": "Atlantic Spotted Dolphin"},
            "Bos taurus": {"taxon_group": "Mammalia", "inat_id": 1,
                           "preferred_common_name": "Cattle"},
        }
        raw = {
            metadata.XC_DATA_FILE: {
                DOLPHIN: {"xc_name": BOVID, "method": "epithet_unique",
                          "aliases": [BOVID, "Stenella plagiodon"]},
            },
            metadata.WIKIDATA_FILE: {
                DOLPHIN: {"aliases": [BOVID, "Stenella plagiodon"]},
            },
        }
        with (
            patch.object(metadata, "load_json", side_effect=lambda path: raw.get(path, {})),
            patch.object(metadata, "load_manual_species_aliases", return_value={}),
            patch.object(metadata, "load_ebird_images", return_value={}),
            patch.object(metadata, "load_sound_classes", return_value={}),
        ):
            taxonomy, stats = metadata.build_taxonomy(inat, [])
        self.assertEqual(taxonomy[DOLPHIN]["xc_name"], "")
        self.assertEqual(taxonomy[DOLPHIN]["xc_aliases"], ["Stenella plagiodon"])
        self.assertEqual(taxonomy[DOLPHIN]["scientific_name_aliases"], ["Stenella plagiodon"])
        self.assertEqual(stats["xc_rejected"], 1)
        self.assertIn("Bos taurus", taxonomy)

    def test_merge_only_scrubs_stale_xc_data_before_publication(self):
        entry = metadata._new_entry(
            taxon_group="Mammalia",
            source_names=[BOVID],
            scientific_name_aliases=[BOVID, "Stenella plagiodon"],
            xc_aliases=[BOVID],
            xc_name=BOVID,
            preferred_common_name="Atlantic Spotted Dolphin",
        )

        def assign_ids(records):
            for record in records:
                record["birdnet_id"] = "BN26249"
            return {"log": []}

        with (
            patch.object(metadata, "load_localized_name_overrides", return_value={}),
            patch.object(metadata, "load_json", return_value={}),
            patch.object(metadata, "_assign_bn_ids", side_effect=assign_ids),
            patch.object(metadata, "assign_lineage"),
            patch.object(metadata, "load_bird_splits", return_value={}),
            patch.object(metadata, "load_model_classes", return_value={}),
            patch.object(metadata, "get_models", return_value=[]),
        ):
            records, _ = metadata.build_metadata(
                {DOLPHIN: entry}, {}, manual_aliases={DOLPHIN: [BOVID]})
        self.assertEqual(records[0]["xc_name"], "")
        self.assertEqual(records[0]["scientific_name_aliases"], ["Stenella plagiodon"])
        self.assertEqual(records[0]["birdnet_id"], "BN26249")
        self.assertEqual(entry["xc_name"], BOVID)  # do not mutate the cache

    def test_collector_does_not_cache_known_wrong_direct_and_synonym_results(self):
        existing = {}
        with (
            patch("sys.argv", ["xenocanto"]),
            patch.object(xenocanto, "setup_shutdown"),
            patch.object(xenocanto, "load_config", return_value={}),
            patch.object(xenocanto, "_get_xc_key", return_value="unused"),
            patch.object(xenocanto, "load_canonical_species", return_value={DOLPHIN: DOLPHIN_RECORD}),
            patch.object(xenocanto, "load_json", return_value=existing),
            patch.object(xenocanto, "save_json"),
            patch.object(xenocanto, "_wikidata_xc_names", return_value={}),
            patch.object(xenocanto, "_xc_lookup_direct", return_value=BOVID),
            patch.object(xenocanto, "_xc_lookup_epithet", return_value=BOVID),
            patch.object(xenocanto, "_gbif_synonyms", return_value=[BOVID, "Stenella plagiodon"]),
            patch.object(xenocanto, "_xc_lookup_english", return_value=BOVID),
        ):
            xenocanto.main()
        self.assertIsNone(existing[DOLPHIN]["xc_name"])


if __name__ == "__main__":
    unittest.main()
