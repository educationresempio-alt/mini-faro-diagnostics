"""Scripted BLE+ / ISO-TP fixtures. No production path can select this transport."""
import ctypes
import json
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from mini_diag.elm import ADAPTER, ELM, can_payloads, read_command
from mini_diag.live import LiveDiagnostics
from mini_diag.live_pids import bitmap, decode, measured
from mini_diag.obd_readonly import ProtocolError
from mini_diag.telemetry import parse_csv
from mini_diag.veepeak_windows import Device, Search, open_rfcomm, paired_devices, service_address

DEVICE = {"id": "001122334455", "name": "VEEPEAK"}
VIN = b"WMW12345678912345"
CAL = b"TESTCAL0001".ljust(16, b"\x00")


def mask(base, pids):
    bits = sum(1 << (32-(p-base)) for p in pids if base < p <= base+32)
    return bits.to_bytes(4, "big")


def frames(ecu, payload):
    if len(payload) <= 7:
        packets = [bytes([len(payload)]) + payload]
    else:
        packets = [bytes([16 | len(payload) >> 8, len(payload) & 255]) + payload[:6]]
        for number, i in enumerate(range(6, len(payload), 7), 1):
            packets.append(bytes([32 | (number % 16)]) + payload[i:i+7])
    return [ecu + " " + packet.ljust(8, b"\xaa").hex(" ").upper() for packet in packets]


class ScriptedAdapter:
    """Only responds to documented commands. The response stream includes echo/prompt and CAN headers."""
    def __init__(self):
        self.commands = []
        self.pending = b""
        self.closed = False
        self.lost = False
        self.missing_freeze = False
        self.protocol = "A6"
        self.ticks = 0

    def sendall(self, wire):
        if not wire.endswith(b"\r") or wire.count(b"\r") != 1:
            raise AssertionError("Invalid command termination")
        command = wire[:-1].decode("ascii")
        self.commands.append(command)
        if command in {"ATZ", "ATI"}:
            lines = ["ELM327 v2.2"]
        elif command == "ATDPN":
            lines = [self.protocol]
        elif command == "ATRV":
            lines = ["12.4V"]
        elif command in ADAPTER:
            lines = ["OK"]
        else:
            lines = self.obd(command)
        self.pending = ("\r".join([command, *lines, ">"])).encode("ascii")

    def obd(self, command):
        if self.lost:
            return ["NO DATA"]
        mode, pid = int(command[:2], 16), int(command[2:4], 16) if len(command)>2 else None
        support = {1: {1, 0x0B, 0x0C, 0x10, 0x20, 0x33, 0x40, 0x4C, 0x60, 0x6A, 0x70, 0x74},
                   2: {2, 0x0C}, 6: {1}, 9: {2, 4, 6, 10}}
        mode_head = bytes([mode+64]) if pid is None else bytes([mode+64, pid])
        body = mode_head + (b"\x00" if mode == 2 else b"")
        if pid is not None and pid%32 == 0:
            packets = frames("7E8", body + mask(pid, support[mode]))
            if mode == 1 and pid == 0:
                packets += frames("7E9", body + mask(0, {0x0C}))
            return packets
        if mode == 1 and pid == 12:
            self.ticks += 1
            return frames("7E8", body + (3200 + self.ticks%200).to_bytes(2, "big")) + frames("7E9", body+b"\x1f\x40")
        data = {
            "0101": bytes.fromhex("81 0C 08 08"), "010B": b"\x64", "0110": b"\x05\xDC", "0133": b"\x63",
            "014C": b"\x80", "016A": bytes.fromhex("03 80 7F 00 00"),
            "0170": bytes.fromhex("07 10 00 0F 00 00 00 00 00 02"), "0174": b"\x01\x10\x00\x00\x00",
            "03": b"\x01\x02\x99", "07": b"\x00", "0A": b"\x00",
            "020200": b"\x00\x00" if self.missing_freeze else b"\x02\x99", "020C00": b"\x10\x00",
            "0601": bytes.fromhex("81 99 FF FB FF F6 00 0A"), "0902": b"\x01"+VIN,
            "0904": b"\x01"+CAL, "0906": bytes.fromhex("01 9A CD 00 12"), "090A": b"\x01"+b"DDE".ljust(20,b"\0"),
        }
        if command not in data:
            return ["NO DATA"]
        return frames("7E8", body + data[command])

    def recv(self, size):
        if self.pending:
            chunk, self.pending = self.pending[:17], self.pending[17:]
            return chunk
        raise TimeoutError()

    def close(self):
        self.closed = True


def simulated(directory, adapter=None, interval=.002):
    adapter = adapter or ScriptedAdapter()
    return LiveDiagnostics(directory, lambda: [DEVICE], lambda d, stop: adapter, interval), adapter


def until(predicate, seconds=4):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        found = predicate()
        if found:
            return found
        time.sleep(0.005)
    raise AssertionError("Timeout waiting for expected state")


class TestCommandChannel(unittest.TestCase):
    def test_wire_command_policy_exhaustive(self):
        for mode in range(256):
            for pid in (None, 0x00, 0x0C, 0x70, 0xED):
                try:
                    wire = read_command(mode, pid)
                except ProtocolError:
                    continue
                self.assertIn(mode, {1, 2, 3, 6, 7, 9, 10})
                self.assertRegex(wire, r"^[A-F0-9]{2,6}$")
                if mode == 2:
                    self.assertTrue(wire.endswith("00"))
                if mode in {3, 7, 10}:
                    self.assertIsNone(pid)
        for args in [(True,0), (1,False), (4,None), (8,0), (0x10,0), (0x22,0), (0x2E,0), (0x31,0), (0x34,0), (1,0xED), (1,"0C\r04")]:
            with self.subTest(args=args), self.assertRaises(ProtocolError):
                read_command(*args)

    def test_adapter_allowlist_and_no_repeat(self):
        stream = ScriptedAdapter()
        elm = ELM(stream, threading.Event(), lambda *x: None, 0)
        for bad in ["", "ATSH7E0", "ATZ\r04", "ATMA", "04", "atZ", "ATZ ", "\r"]:
            with self.subTest(bad=bad), self.assertRaises(ProtocolError):
                elm.adapter(bad)
        self.assertEqual(stream.commands, [])
        self.assertEqual(elm.adapter("ATI"), ["ELM327 V2.2"])
        self.assertEqual(stream.commands, ["ATI"])

    def test_socket_timeout_preserves_partial_response(self):
        left,right = socket.socketpair()
        with left, right:
            left.settimeout(.01)
            right.sendall(b"7E8 03")
            events = []
            elm = ELM(left, threading.Event(), lambda *event: events.append(event), 0)
            with self.assertRaises(TimeoutError):
                elm.read(1,12,timeout=.05)
            self.assertEqual(right.recv(20), b"010C\r")
            self.assertEqual(events[0][1:3], (b"7E8 03","incompleta"))

    def test_cancel_before_send_or_during_read(self):
        left,right = socket.socketpair()
        stop = threading.Event()
        with left, right:
            left.settimeout(.01)
            timer = threading.Timer(.04,stop.set)
            timer.start()
            try:
                elm = ELM(left,stop,lambda *x:None,0)
                with self.assertRaises(InterruptedError):
                    elm.read(1,12)
                with self.assertRaises(InterruptedError):
                    elm.read(1,5)
                right.settimeout(.03)
                self.assertEqual(right.recv(20), b"010C\r")
                with self.assertRaises(TimeoutError):
                    right.recv(20)
            finally:
                timer.join()

    def test_unsolicited_bytes_after_prompt_reject(self):
        left,right = socket.socketpair()
        with left,right:
            right.sendall(b"OK\r>04\r")
            with self.assertRaises(ProtocolError):
                ELM(left,threading.Event(),lambda *x:None,0).adapter("ATH1")

    def test_windows_service_class_address(self):
        family,address,service,channel = struct.unpack("<HQ16sI",service_address(DEVICE["id"]))
        self.assertEqual((family,address,channel),(32,0x001122334455,0))
        self.assertEqual(service.hex(),"0111000000000010800000805f9b34fb")
        if sys.platform == "win32":
            self.assertEqual(ctypes.sizeof(Device),560)
            self.assertEqual(ctypes.sizeof(Search),40 if ctypes.sizeof(ctypes.c_void_p)==8 else 32)

    @unittest.skipUnless(sys.platform == "win32", "Richiede Winsock Windows")
    def test_native_winsock_connect_select_and_io_via_loopback(self):
        create_socket = socket.socket
        with create_socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            listener.settimeout(2)
            ipv4 = struct.pack("<H", socket.AF_INET) + struct.pack("!H4s8x", listener.getsockname()[1],
                                                                   socket.inet_aton("127.0.0.1"))
            # Only replace the socket family and sockaddr. Use the actual ws2_32.connect,
            # select, cancellation checks, SO_ERROR and send/recv from the Windows backend.
            with patch("mini_diag.veepeak_windows.service_address", return_value=ipv4), \
                 patch("mini_diag.veepeak_windows.socket.socket", side_effect=lambda *args: create_socket()):
                client = open_rfcomm(DEVICE, threading.Event())
            with client, listener.accept()[0] as peer:
                client.sendall(b"ATI\r")
                self.assertEqual(peer.recv(4), b"ATI\r")
                peer.sendall(b"ELM327 v2.2\r>")
                self.assertEqual(client.recv(64), b"ELM327 v2.2\r>")

    @unittest.skipUnless(sys.platform == "win32", "Richiede le strutture Bluetooth Windows")
    def test_windows_cache_only_exact_paired_name_handles_closed(self):
        records = iter([("VEEPEAK", 1, True), ("altro", 2, True), ("Veepeak", 3, False), ("VEEPEAK", 4, True)])
        closed = []
        def following(handle, device_pointer):
            device = ctypes.cast(device_pointer, ctypes.POINTER(Device)).contents
            try:
                name, address, remembered = next(records)
            except StopIteration:
                ctypes.set_last_error(259)
                return False
            device.name, device.address, device.remembered = name, address, remembered
            return True
        def first(search_pointer, device_pointer):
            search = ctypes.cast(search_pointer, ctypes.POINTER(Search)).contents
            self.assertFalse(search.inquiry or search.unknown)
            following(77, device_pointer)
            return 77
        def close(handle):
            closed.append(handle)
            return True
        dll = SimpleNamespace(BluetoothFindFirstDevice=first, BluetoothFindNextDevice=following, BluetoothFindDeviceClose=close)
        with patch("mini_diag.veepeak_windows.ctypes.WinDLL", return_value=dll):
            found = paired_devices()
        self.assertEqual([x["id"] for x in found], ["000000000001", "000000000004"])
        self.assertEqual(closed, [77])


class TestCAN(unittest.TestCase):
    def test_interleaved_ecus_and_padding(self):
        payload = b"\x49\x04\x01"+CAL
        first,second = frames("7E8",payload), frames("7E9",payload)
        result,bad = can_payloads([x for pair in zip(first,second) for x in pair], "6")
        self.assertEqual(result, {"7E8":[payload],"7E9":[payload]})
        self.assertFalse(bad)

    def test_wrap_sequence_extended_spaced_header(self):
        payload = bytes(range(160))
        result,bad = can_payloads(frames("18 DA F1 10",payload),"7")
        self.assertEqual(result,{"18DAF110":[payload]})
        self.assertFalse(bad)

    def test_malformed_responder_never_contaminates_other(self):
        good = frames("7E9",bytes.fromhex("41 0C 03 20"))
        for badline in ["7E8 09 41", "7E8 21 00", "7E8 10 09 41", "7E8 01 XX", "7E8 00"]:
            with self.subTest(line=badline):
                result,errors=can_payloads([badline,*good],"6")
                self.assertEqual(set(result),{"7E9"})
                self.assertIn("7E8",errors)

    def test_missing_frame_and_errors(self):
        packet=frames("7E8",b"\x49\x02\x01"+VIN)
        for lines in (packet[:-1], [packet[0],packet[-1]], [*packet, "BUFFER FULL"], ["NO DATA"]):
            result,bad=can_payloads(lines,"6")
            self.assertFalse(result)
            self.assertTrue(bad)
        with self.assertRaises(ProtocolError):
            can_payloads(packet,"3")


class TestSensors(unittest.TestCase):
    def test_masks_and_bank_specific_delta(self):
        data=bytes.fromhex("33 10 00 0F 00 20 00 22 00 08")
        items=measured(0x70,data)
        a=[s for s in items if " A ·" in s["label"]]
        b=[s for s in items if " B ·" in s["label"]]
        self.assertEqual([s["value"] for s in a],[128,120,-8])
        self.assertEqual([s["value"] for s in b],["anello chiuso",272])
        self.assertEqual(measured(0x70,b"\0"*10),[])
        with self.assertRaises(ProtocolError):
            measured(0x70,data[:-1])

    def test_invalid_status_disables_comparison_and_labels_quality(self):
        result=measured(0x71,bytes.fromhex("07 FF 00 00 00 03"))
        self.assertEqual(len(result),3)
        self.assertIn("quality",result[-1])
        self.assertFalse(any("scarto" in r["label"] for r in result))

    def test_air_channels_and_no_crossbank_pair(self):
        for pid in [0x6A,0x6C,0x72]:
            v=measured(pid,bytes.fromhex("09 FF 00 00 80"))
            self.assertEqual(len(v),2)
            self.assertEqual(v[0]["value"],100)
            self.assertAlmostEqual(v[1]["value"],12800/255)
            self.assertFalse(any("scarto" in r["label"] for r in v))
        self.assertEqual(measured(0x74,bytes.fromhex("02 00 09 01 00"))[0]["value"],2560)

    def test_signed_dpf_and_exhaust_sensor_flags(self):
        self.assertEqual(measured(0x7A,bytes.fromhex("05 FF 9C FF FF 00 C8"))[0]["value"],-1)
        self.assertEqual(len(measured(0x78,bytes.fromhex("04 00 00 00 00 03 E8 00 00"))),1)
        self.assertEqual(measured(0x6F,bytes.fromhex("02 00 64"))[0]["value"],100)
        self.assertEqual(len(measured(0x14,b"\x4b\xff")),1)

    def test_dtc_and_freeze_are_distinct(self):
        self.assertEqual(decode(3,None,bytes.fromhex("43 01 02 99"))["codes"],["P0299"])
        self.assertEqual(decode(2,2,bytes.fromhex("42 02 00 00 00"))["freeze_dtc"],[])
        self.assertEqual(decode(2,12,bytes.fromhex("42 0C 00 10 00"))["signals"][0]["value"],1024)
        for args in [(1,12,b"\x7f\x01\x12"),(2,12,bytes.fromhex("42 0C 01 10 00")),(3,None,b"\x43\x01"),(1,12,b"\x41\x0b\x12")]:
            with self.assertRaises(ProtocolError):
                decode(*args)

    def test_readiness_and_bitmaps(self):
        r=decode(1,1,bytes.fromhex("41 01 82 0C 08 08"))["readiness"]
        self.assertTrue(r["MIL"]); self.assertEqual(r["DTC_memorizzati"],2)
        self.assertIn({"test":"Sovralimentazione","completo":False},r["monitor"])
        self.assertEqual(bitmap(224,b"\x80\x00\x00\x01"),[225])

    def test_identity_records_and_bad_lengths(self):
        self.assertEqual(decode(9,2,b"\x49\x02\x01"+VIN)["records"],[VIN.decode()])
        self.assertEqual(decode(9,4,b"\x49\x04\x02"+CAL+CAL)["records"],["TESTCAL0001"]*2)
        self.assertEqual(decode(9,6,bytes.fromhex("49 06 01 01 AB 00 00"))["records"],["01AB0000"])
        for bad in (b"\x49\x04\x02"+CAL, b"\x49\x04\x01"+b"\xff"*16):
            with self.assertRaises(ProtocolError):
                decode(9,4,bad)

    def test_monitor_signed_limits_and_multi_record(self):
        rec=bytes.fromhex("01 81 99 FF FB FF F6 00 0A")
        valid=decode(6,1,b"\x46"+rec*2)["test"]
        self.assertEqual(len(valid),2)
        self.assertEqual(valid[0]["valore"],-.5)
        self.assertEqual(valid[0]["esito"],"entro i limiti ECU")
        self.assertEqual(decode(6,1,b"\x46"+rec[:3]+bytes(6))["test"][0]["esito"],"monitor non completato")
        self.assertEqual(decode(6,1,b"\x46"+rec[:2]+b"\xff"+rec[3:])["test"][0]["esito"],"scala non interpretata")
        with self.assertRaises(ProtocolError):
            decode(6,1,b"\x46"+rec[:-1])

class TestAcquisition(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.live, self.adapter = simulated(self.temp.name)
        self.addCleanup(self.live.close)

    def start_active(self):
        self.assertEqual(self.adapter.commands, [])
        self.live.start()
        until(lambda: self.live.status()["ecu_connected"])

    def test_multiple_candidates_requires_choice_and_no_parsing_untrusted_id(self):
        self.live.discover = lambda:[DEVICE, {**DEVICE, "id":"001122334466"}]
        self.live.start()
        until(lambda:self.live.status()["phase"]=="choose")
        self.assertFalse(self.adapter.commands)
        self.live.start("123456789012")
        until(lambda:self.live.status()["phase"]=="error")
        self.assertFalse(self.adapter.commands)
        with self.assertRaises(ValueError):
            self.live.start("ATZ\r")
        self.live.start(DEVICE["id"])
        until(lambda:self.live.status()["ecu_connected"])

    def test_no_device_or_unsupported_protocol(self):
        self.live.discover = lambda:[]
        self.live.start()
        until(lambda:self.live.status()["phase"]=="missing")
        self.assertFalse(self.adapter.commands)
        self.live.discover = lambda:[DEVICE]
        self.adapter.protocol = "A3"
        self.live.start()
        until(lambda:self.live.status()["phase"]=="error")
        self.assertFalse(self.live.status()["ecu_connected"])
        self.assertTrue(self.adapter.closed)
        self.assertNotIn("03",self.adapter.commands)

    def test_bad_bitmap_does_not_report_ecu(self):
        self.adapter.lost = True
        self.live.start()
        until(lambda:self.live.status()["phase"]=="error")
        self.assertFalse(self.live.status()["ecus"])
        self.assertFalse(self.live.status()["ecu_connected"])

    def test_scope_and_can_sources_and_trace(self):
        self.start_active()
        self.live.snapshot()
        until(lambda:self.live.status()["snapshot"]=="completata")
        data=self.live.status()
        a,b=data["ecus"]["7E8"],data["ecus"]["7E9"]
        self.assertEqual(b["supported"]["01"],["0C"])
        self.assertNotIn("0170",b["readings"])
        self.assertEqual(b["readings"]["010C"]["signals"][0]["value"],2000)
        self.assertEqual(a["readings"]["0170"]["signals"][-1]["value"],-8)
        self.assertEqual(a["readings"]["03"]["codes"],["P0299"])
        self.assertEqual(b["readings"]["03"]["quality"],"indisponibile")
        self.assertEqual(a["readings"]["020C"]["signals"][0]["value"],1024)
        self.assertEqual(a["readings"]["0906"]["records"],["9ACD0012"])
        self.assertEqual(a["readings"]["0601"]["test"][0]["valore"],-.5)
        self.live.close()
        self.assertTrue(self.adapter.closed)
        self.assertFalse(self.live.status()["ecu_connected"])
        rows=[json.loads(l) for l in self.live.trace_bytes(data["trace"]).splitlines()]
        self.assertEqual(rows[0]["event"],"start")
        self.assertEqual(rows[-1]["event"],"end")
        self.assertTrue(any(r.get("source")=="7E8" and r.get("request")=="0170" for r in rows))
        row=next(r for r in rows if r.get("tx")=="0902")
        self.assertIn(b"7E8 10",bytes.fromhex(row["rx_hex"]))
        self.assertNotIn("0171",self.adapter.commands)
        self.assertFalse(any(c in self.adapter.commands for c in ("04","08","ATMA")))
        with self.assertRaises(ValueError):
            self.live.trace_path("../firmware/manifest.json")

    def test_snapshot_without_freeze_does_not_reuse_old_frame(self):
        self.start_active()
        self.live.snapshot()
        until(lambda:self.live.status()["snapshot"]=="completata")
        previous=self.adapter.commands.count("020C00")
        self.adapter.missing_freeze=True
        self.live.snapshot()
        until(lambda:self.live.status()["snapshot"]=="completata")
        self.assertEqual(self.adapter.commands.count("020C00"),previous)
        readings=self.live.status()["ecus"]["7E8"]["readings"]
        self.assertEqual(readings["0202"]["freeze_dtc"],[])
        self.assertNotIn("020C",readings)

    def test_csv_reimports_per_source_and_preserves_absolute_pressure(self):
        self.start_active()
        until(lambda: "010B" in self.live.status()["ecus"]["7E8"]["readings"])
        self.live.close()
        ident = self.live.status()["trace"]
        raw = self.live.trace_csv(ident, "7E8")
        session = parse_csv(raw, filename="MINI_7E8.csv")
        self.assertNotIn(b"7E9", raw)
        map_signal = next(s for s in session["signals"] if "collettore" in s["label"])
        self.assertEqual(map_signal["pressure_basis"], "absolute")
        self.assertGreater(len(session["samples"]), 0)
        with self.assertRaises(ValueError):
            self.live.trace_csv(ident, "7EA")
        with self.assertRaises(ValueError):
            self.live.trace_csv(ident, "../../")

    def test_watch_requires_supported_parameter_from_selected_ecu(self):
        self.start_active()
        for source,pid in [("7E9",0x70),("7EA",0x0C),("7E8",True),("7E8","010C"),("7E8",0)]:
            with self.assertRaises(ValueError):
                self.live.watch(source,pid)
        self.live.watch("7E8",0x70)
        until(lambda:self.adapter.commands.count("0170")>=3)
        self.assertEqual(self.live.status()["watch"],{"source":"7E8","pid":0x70})

    def test_disconnect_and_retry_begin_new_session(self):
        self.start_active()
        first=self.live.status()["trace"]
        self.adapter.lost=True
        until(lambda:self.live.status()["phase"]=="error")
        self.assertFalse(self.live.status()["ecu_connected"])
        self.adapter.lost=False
        self.live.start()
        until(lambda:self.live.status()["ecu_connected"])
        self.assertNotEqual(first,self.live.status()["trace"])
        self.assertTrue(self.live.trace_path(first).is_file())

    def test_unavailable_sensor_does_not_disconnect_a_responsive_ecu(self):
        original = self.adapter.obd
        def partial(command):
            if command.startswith("01") and int(command[2:], 16) % 32:
                return ["NO DATA"]
            return original(command)
        self.adapter.obd = partial
        self.start_active()
        until(lambda: self.adapter.commands.count("0100") >= 3)
        self.assertTrue(self.live.status()["ecu_connected"])
        self.assertEqual(self.live.status()["ecus"]["7E8"]["readings"]["010C"]["quality"], "indisponibile")

    def test_duplicate_connect_and_stop_during_open(self):
        calls=[]
        def delayed(device,stop):
            calls.append(device)
            stop.wait(2)
            raise InterruptedError()
        self.live.opener=delayed
        for _ in range(5):
            self.live.start()
        until(lambda:bool(calls))
        self.live.close()
        self.assertEqual(len(calls),1)
        self.assertEqual(self.live.status()["phase"],"stopped")
        self.assertFalse(self.adapter.commands)
