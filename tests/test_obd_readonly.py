import unittest

from mini_diag.obd_readonly import (ProtocolError, READ_PIDS, build_request,
    validate_request, decode_live_payload, decode_dtc_payload, policy_summary)


class ObdReadonlyTests(unittest.TestCase):
    def test_all_permitted_requests_are_canonical(self):
        for pid in READ_PIDS:
            self.assertEqual(validate_request(build_request(1, pid)), f"01{pid:02X}")
        for mode in (3, 7, 10):
            self.assertEqual(validate_request(build_request(mode)), f"{mode:02X}")

    def test_active_and_unimplemented_services_are_blocked(self):
        for mode in (0x04, 0x08, 0x10, 0x11, 0x14, 0x27, 0x2E, 0x31, 0x34, 0x36, 0x3E, 0x02, 0x09):
            with self.subTest(mode=mode), self.assertRaises(ProtocolError):
                build_request(mode)

    def test_unimplemented_pids_blocked(self):
        for pid in (0x4C, 0x70, 0x71, 0xFF):
            with self.assertRaises(ProtocolError):
                build_request(1, pid)

    def test_no_command_injection_or_auto_cleanup(self):
        for command in ("", "04", "010C\r04", "010C\n", "010C;04", "01 0C", "010c",
                        "ATZ", "AT SH 7E0", "0x010C", "010C04", "03\x00", "03\t", " 03", b"03"):
            with self.subTest(command=command), self.assertRaises(ProtocolError):
                validate_request(command)

    def test_typed_input_is_strict(self):
        for mode in (True, 1.0, "1", -1, 256, None):
            with self.assertRaises(ProtocolError):
                build_request(mode, 12)
        with self.assertRaises(ProtocolError):
            build_request(3, 0)
        with self.assertRaises(ProtocolError):
            build_request(1, True)

    def test_rpm_and_mass_flow(self):
        self.assertEqual(decode_live_payload(bytes.fromhex("410C1F40"))["value"], 2000)
        self.assertEqual(decode_live_payload(bytes.fromhex("41100FA0"))["value"], 40)

    def test_pressure_keeps_absolute_basis(self):
        for payload, expected in (("410BC8", 200), ("413364", 100)):
            result = decode_live_payload(bytes.fromhex(payload))
            self.assertEqual(result["value"], expected)
            self.assertEqual(result["unit"], "kPa")
            self.assertEqual(result["pressure_basis"], "absolute")

    def test_coolant_throttle_voltage(self):
        self.assertEqual(decode_live_payload(bytes.fromhex("410582"))["value"], 90)
        throttle = decode_live_payload(bytes.fromhex("4111FF"))
        self.assertAlmostEqual(throttle["value"], 100)
        self.assertIn("generica", throttle["label"])
        self.assertIn("pedale", throttle["interpretation_limit"])
        self.assertAlmostEqual(decode_live_payload(bytes.fromhex("414236B0"))["value"], 14)

    def test_supported_bitmap_bit_order(self):
        result = decode_live_payload(bytes.fromhex("410080000001"))
        self.assertEqual(result["supported_pids"], ["01", "20"])
        result = decode_live_payload(bytes.fromhex("412000000001"))
        self.assertEqual(result["supported_pids"], ["40"])

    def test_monitor_mil_count_not_readiness_guess(self):
        result = decode_live_payload(bytes.fromhex("410183076504"))
        self.assertTrue(result["mil_on"])
        self.assertEqual(result["stored_dtc_count"], 3)
        self.assertTrue(result["readiness_not_decoded"])

    def test_strict_payload_lengths_and_mode(self):
        for payload in (b"", b"410C1F40", bytes.fromhex("410C1F"), bytes.fromhex("410C1F4000"),
                        bytes.fromhex("04410C1F40"), bytes.fromhex("7F0122"), bytes.fromhex("414CFF"),
                        bytes.fromhex("4100000000"), bytes.fromhex("41018307")):
            with self.subTest(payload=payload), self.assertRaises(ProtocolError):
                decode_live_payload(payload)

    def test_standard_dtc_counted(self):
        payload = bytes.fromhex("43030133D0161131")
        self.assertEqual(decode_dtc_payload(payload, layout="can_counted"), ["P0133", "U1016", "P1131"])

    def test_standard_dtc_legacy_padding(self):
        self.assertEqual(decode_dtc_payload(bytes.fromhex("43013300000000"), layout="pairs"), ["P0133"])

    def test_dtc_pending_permanent_and_empty(self):
        self.assertEqual(decode_dtc_payload(bytes.fromhex("4701D016"), 7, layout="can_counted"), ["U1016"])
        self.assertEqual(decode_dtc_payload(bytes.fromhex("4A00"), 10, layout="can_counted"), [])
        self.assertEqual(decode_dtc_payload(bytes.fromhex("430000"), layout="pairs"), [])

    def test_dtc_count_mismatch_and_padding_rejected(self):
        for value in ("43020133", "43000133", "43010000", "4301013300"):
            with self.assertRaises(ProtocolError):
                decode_dtc_payload(bytes.fromhex(value), layout="can_counted")
        with self.assertRaises(ProtocolError):
            decode_dtc_payload(bytes.fromhex("4300000133"), layout="pairs")

    def test_dtc_layout_required_and_service_matched(self):
        with self.assertRaises(TypeError):
            decode_dtc_payload(bytes.fromhex("43010133"))
        for value in ("483D", "4400", "7F0311", "4700"):
            with self.assertRaises(ProtocolError):
                decode_dtc_payload(bytes.fromhex(value), layout="can_counted")
        with self.assertRaises(ProtocolError):
            decode_dtc_payload(bytes.fromhex("43010133"), layout="guess")

    def test_large_payload_rejected(self):
        with self.assertRaises(ProtocolError):
            decode_dtc_payload(bytes(1025), layout="pairs")

    def test_policy_does_not_claim_hardware(self):
        policy = policy_summary()
        self.assertFalse(policy["live_acquisition"])
        self.assertFalse(policy["ecu_write"])
        self.assertFalse(policy["dtc_clear"])
        self.assertEqual(policy["hardware_transport"], "not_implemented")


if __name__ == "__main__":
    unittest.main()
