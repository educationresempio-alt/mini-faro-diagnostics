"""Evidence-integrity, confinement and actual-six-file regression tests."""
import hashlib
import copy
import json
import re
import tempfile
import unittest
from pathlib import Path

from mini_diag.firmware import (
    EXPECTED_IDS, FirmwareAuditError, audit, compare_bytes, render_dossier, write_reports,
)

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless((ROOT / "firmware").exists(), "Dossier firmware privato non distribuito.")
class ActualFirmwareTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = audit(ROOT)

    def test_six_expected_hashes_verified(self):
        self.assertEqual(self.report["evidence"]["files_verified"], 6)
        self.assertEqual(self.report["evidence"]["image_size_bytes"], 2097152)
        for value in self.report["files"].values():
            self.assertTrue(value["hash_matches_manifest"])

    def test_actual_differences(self):
        matrix = self.report["difference_matrix_bytes"]
        self.assertEqual(matrix["OBD_VR"]["OBD_STAGE1"], 2918)
        self.assertEqual(matrix["OBD_STAGE1"]["OBD_DPF_EGR"], 550)
        self.assertEqual(matrix["OBD_VR"]["OBD_DPF_EGR"], 3468)
        self.assertEqual(matrix["BENCH_NR"]["BENCH_STAGE1"], 2918)
        self.assertEqual(matrix["BENCH_STAGE1"]["BENCH_DPF_EGR"], 550)
        self.assertEqual(matrix["BENCH_NR"]["BENCH_DPF_EGR"], 3468)
        for a in EXPECTED_IDS:
            for b in EXPECTED_IDS:
                self.assertEqual(matrix[a][b], matrix[b][a])

    def test_transforms_equal_but_chronology_unproven(self):
        relationships = self.report["relationships"]
        self.assertTrue(relationships["stage1_changes_same_positions_and_values"])
        self.assertTrue(relationships["second_step_changes_same_positions_and_values"])
        self.assertTrue(relationships["chronology_inferred_not_proven"])
        self.assertEqual(relationships["stage1_second_step_overlap_positions_obd"], 0)
        self.assertEqual(relationships["stage1_second_step_overlap_positions_bench"], 0)

    def test_header_only_cross_family_difference(self):
        relationships = self.report["relationships"]
        self.assertTrue(relationships["obd_bench_header_changes_identical_in_all_three_pairs"])
        self.assertTrue(relationships["header_changes_disjoint_from_both_transformations"])
        for pair in relationships["obd_bench_pairs"]:
            self.assertEqual(pair["different_bytes"], 45)
            self.assertTrue(pair["all_different_bench_values_are_ff"])
            self.assertTrue(pair["differences_confined_to_first_64_bytes"])
            self.assertTrue(pair["identical_after_file_offset_0x40"])

    def test_uniform_first_mebibyte_is_not_declared_full_backup(self):
        for key in EXPECTED_IDS:
            item = self.report["files"][key]
            expected_ff = 1048576 if key.startswith("BENCH") else 1048576 - 45
            self.assertEqual(item["first_mebibyte_ff_bytes"], expected_ff)
        for flag in ("ecu_checksum_verified", "oem_originality_verified",
                     "installed_vehicle_software_verified", "physical_ecu_identified"):
            self.assertFalse(self.report["evidence"][flag])

    def test_identifier_evidence_not_from_filename(self):
        for key, item in self.report["files"].items():
            strings = item["identifiers"]
            self.assertEqual(strings["EDC17_C41"]["count"], 1)
            self.assertEqual(strings["EDC17C50"]["count"], 0)
            declared = json.loads((ROOT / "pilot" / "identifiers.json").read_text(encoding="utf-8"))
            self.assertEqual(set(strings), set(declared))
            raw = (ROOT / item["file"]).read_bytes()
            for identifier in declared:
                self.assertEqual(strings[identifier]["count"], raw.count(identifier.encode("ascii")))

    def test_no_differential_write_payload_is_exported(self):
        for comparison in self.report["comparisons"].values():
            self.assertNotIn("patch", comparison)
            self.assertNotIn("before_values", comparison)
            self.assertNotIn("after_values", comparison)
            self.assertNotIn("individual_offsets", comparison)
            self.assertEqual(comparison["block_size"], 65536)
        for key, item in self.report["files"].items():
            self.assertEqual(sum(block["size_bytes"] for block in item["blocks_64k"]), item["bytes"])

    def test_html_report_is_offline_and_contains_all_six_hashes(self):
        rendered = render_dossier(self.report)
        self.assertIn('<html lang="it">', rendered)
        self.assertIn("script-src 'none'", rendered)
        self.assertNotRegex(rendered, r"(?i)<script\b|<link\b|@import|url\(")
        self.assertNotRegex(rendered, r"(?i)(?:src|href)\s*=\s*[\"']https?://")
        for item in self.report["files"].values():
            self.assertIn(item["sha256"], rendered)

    def test_html_svg_contains_exact_32_block_counts(self):
        rendered = render_dossier(self.report)
        rows = re.findall(r'data-series="([^"]+)" data-block="(\d+)" data-count="(\d+)"', rendered)
        self.assertEqual(len(rows), 64)
        for series, total in (("base_stage1", 2918), ("stage1_dpf_egr", 550)):
            selected = [(int(index), int(count)) for label, index, count in rows if label == series]
            self.assertEqual([index for index, _ in selected], list(range(32)))
            self.assertEqual(sum(count for _, count in selected), total)

    def test_html_escapes_supplied_filename(self):
        report = copy.deepcopy(self.report)
        report["files"]["OBD_VR"]["file"] = "firmware/<img src=x onerror=alert(1)>.bin"
        rendered = render_dossier(report)
        self.assertNotIn("<img", rendered)
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;.bin", rendered)


class BinaryComparisonTests(unittest.TestCase):
    def test_rejects_unequal_lengths(self):
        with self.assertRaises(FirmwareAuditError):
            compare_bytes(b"abc", b"ab")

    def test_suffix_and_consecutive_changes_counted(self):
        result = compare_bytes(b"abcdef", b"abXYeZ")
        self.assertEqual(result["different_bytes"], 3)
        self.assertEqual(result["contiguous_runs_count"], 2)
        self.assertEqual(result["longest_run_bytes"], 2)
        self.assertEqual(result["identical_bytes"], 3)

    def test_cross_block_differences(self):
        a = b"A" * 8192
        b = a[:4095] + b"BC" + a[4097:]
        result = compare_bytes(a, b, block_size=4096)
        self.assertEqual(result["changed_4k_pages_count"], 2)
        self.assertEqual([x["different_bytes"] for x in result["coarse_changed_blocks"]], [1, 1])

    def test_invalid_fine_block_size_rejected(self):
        for size in (1, 4095, 0, -1, True, 1.5):
            with self.assertRaises(FirmwareAuditError):
                compare_bytes(b"a", b"b", size)

    def test_empty_comparison(self):
        result = compare_bytes(b"", b"")
        self.assertEqual(result["different_percent"], 0)
        self.assertEqual(result["different_bytes"], 0)


class EvidenceBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "firmware").mkdir()
        self.manifest = {}
        for index, key in enumerate(EXPECTED_IDS):
            blob = bytes([index]) * 4096
            name = f"firmware/{key}.bin"
            (self.root / name).write_bytes(blob)
            self.manifest[key] = {"file": name, "bytes": len(blob), "sha256": hashlib.sha256(blob).hexdigest()}
        self.save_manifest()

    def tearDown(self):
        self.tmp.cleanup()

    def save_manifest(self):
        (self.root / "firmware/manifest.json").write_text(json.dumps(self.manifest), encoding="utf-8")

    def test_corruption_stops_analysis(self):
        (self.root / self.manifest["OBD_VR"]["file"]).write_bytes(b"z" * 4096)
        with self.assertRaisesRegex(FirmwareAuditError, "SHA-256"):
            audit(self.root)

    def test_truncation_stops_analysis(self):
        (self.root / self.manifest["OBD_VR"]["file"]).write_bytes(b"z")
        with self.assertRaisesRegex(FirmwareAuditError, "Dimensione"):
            audit(self.root)

    def test_verified_unequal_sizes_still_rejected(self):
        item = self.manifest["OBD_VR"]
        blob = b"z" * 4095
        (self.root / item["file"]).write_bytes(blob)
        item["bytes"] = len(blob)
        item["sha256"] = hashlib.sha256(blob).hexdigest()
        self.save_manifest()
        with self.assertRaisesRegex(FirmwareAuditError, "dimensioni differenti"):
            audit(self.root)

    def test_path_escape_rejected(self):
        self.manifest["OBD_VR"]["file"] = "firmware/../../outside.bin"
        self.save_manifest()
        with self.assertRaisesRegex(FirmwareAuditError, "Percorso"):
            audit(self.root)

    def test_duplicate_file_rejected(self):
        self.manifest["OBD_STAGE1"] = self.manifest["OBD_VR"].copy()
        self.save_manifest()
        with self.assertRaisesRegex(FirmwareAuditError, "duplicato"):
            audit(self.root)

    def test_manifest_duplicate_key_rejected(self):
        raw = json.dumps(self.manifest)
        raw = raw[:-1] + ', "OBD_VR": {} }'
        (self.root / "firmware/manifest.json").write_text(raw, encoding="utf-8")
        with self.assertRaisesRegex(FirmwareAuditError, "duplicata"):
            audit(self.root)

    def test_manifest_unknown_entry_rejected(self):
        self.manifest["EXTRA"] = {}
        self.save_manifest()
        with self.assertRaisesRegex(FirmwareAuditError, "esattamente"):
            audit(self.root)

    def test_reports_never_overwrite_evidence(self):
        before = {p.name: p.read_bytes() for p in (self.root / "firmware").iterdir()}
        with self.assertRaises(FirmwareAuditError):
            write_reports(self.root, self.root / "firmware/reports")
        paths = write_reports(self.root)
        self.assertEqual(len(paths), 6)
        self.assertEqual(before, {p.name: p.read_bytes() for p in (self.root / "firmware").iterdir()})

    def test_existing_report_symlink_rejected(self):
        reports = self.root / "reports"
        reports.mkdir()
        try:
            (reports / "firmware_audit.json").symlink_to(self.root / "firmware/OBD_VR.bin")
        except (OSError, NotImplementedError):
            self.skipTest("Symlink unavailable on this system")
        with self.assertRaisesRegex(FirmwareAuditError, "Destinazione"):
            write_reports(self.root)

    def test_evidence_symlink_rejected(self):
        path = self.root / "firmware/OBD_VR.bin"
        blob = path.read_bytes()
        path.unlink()
        target = self.root / "outside.bin"
        target.write_bytes(blob)
        try:
            path.symlink_to(target)
        except (OSError, NotImplementedError):
            self.skipTest("Symlink unavailable on this system")
        with self.assertRaises(FirmwareAuditError):
            audit(self.root)


if __name__ == "__main__":
    unittest.main()
