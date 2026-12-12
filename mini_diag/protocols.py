"""OBD emission replies as delivered by an ELM327 with headers enabled."""
import re

from .elm import can_payloads
from .live_pids import BASES, decode
from .obd_readonly import DTC_MODES, ProtocolError, decode_dtc_payload


PROTOCOLS = {
    "1": "SAE J1850 PWM", "2": "SAE J1850 VPW", "3": "ISO 9141-2",
    "4": "ISO 14230-4 KWP · 5 baud", "5": "ISO 14230-4 KWP · fast init",
    "6": "ISO 15765-4 · 11 bit / 500 kbit/s", "7": "ISO 15765-4 · 29 bit / 500 kbit/s",
    "8": "ISO 15765-4 · 11 bit / 250 kbit/s", "9": "ISO 15765-4 · 29 bit / 250 kbit/s",
}
LEGACY = frozenset("12345")
SOURCE = re.compile(r"7E[89A-F]|18DAF1[0-9A-F]{2}|OBD-[0-9A-F]{2}")


def fault_modes(protocol):
    return (3, 7) if protocol in LEGACY else (3, 7, 10)


def elm_protocol(lines):
    if len(lines) == 1 and re.fullmatch("A?[1-9]", lines[0]):
        return lines[0][-1]
    return None


def j1850_crc(data):
    crc = 0xff
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = ((crc << 1) ^ (0x1d if crc & 0x80 else 0)) & 0xff
    return crc ^ 0xff


def response_packets(lines, protocol):
    if protocol not in LEGACY:
        return can_payloads(lines, protocol)
    packets, issues = {}, {}
    for line in lines:
        line = line.removeprefix("SEARCHING...").strip()
        line = re.sub(r"^BUS INIT:\s*\.*\s*OK\s*", "", line)
        if not line:
            continue
        if not re.fullmatch(r"[A-F0-9]{2}(?: +[A-F0-9]{2}){4,10}", line):
            return {}, {"ELM": "Transazione OBD senza frame verificabile."}
        frame = bytes.fromhex(line)
        fmt, target, addr = frame[:3]
        source = f"OBD-{addr:02X}"
        if protocol in {"4", "5"}:
            if fmt & 0xC0 != 0x80 or target != 0xF1:
                continue
            if fmt & 0x3f != len(frame) - 4:
                issues[source] = "Lunghezza KWP incoerente."
                continue
        elif (fmt, target) != (0x41 if protocol == "1" else 0x48, 0x6B):
            continue
        check = j1850_crc(frame[:-1]) if protocol in {"1", "2"} else sum(frame[:-1]) & 0xff
        if frame[-1] != check:
            issues[source] = "Checksum del frame OBD non valido."
            continue
        packets.setdefault(source, []).append(frame[3:-1])
    for source in issues:
        packets.pop(source, None)
    return packets, issues


def decode_packets(mode, pid, packets, protocol):
    """Keep the original payloads for evidence and interpret only their declared layout."""
    if protocol in LEGACY and mode not in {1, 2, 3, 7}:
        raise ProtocolError("Formato del servizio non convalidato per questo protocollo.")
    while len(packets) > 1 and packets[0] == bytes((0x7f, mode, 0x78)):
        packets = packets[1:]
    if not packets:
        raise ProtocolError("Nessuna risposta dalla centralina.")
    if protocol in LEGACY and mode in DTC_MODES and packets[0][:1] != b"\x7f":
        codes = []
        for packet in packets:
            if len(packet) != 7:
                raise ProtocolError("Record DTC OBD incompleto.")
            codes.extend(decode_dtc_payload(packet, mode, layout="pairs"))
        if len(set(packets)) != len(packets) or len(set(codes)) != len(codes):
            raise ProtocolError("Record DTC duplicato o ambiguo.")
        return {"codes": codes}
    if len(packets) == 1:
        return decode(mode, pid, packets[0])
    if mode == 6 and pid not in BASES and protocol not in LEGACY:
        return {"test": [t for packet in packets for t in decode(mode, pid, packet)["test"]]}
    raise ProtocolError("Risposta duplicata o ambigua.")
