"""Pure offline helpers for a deliberately small, read-only J1979 subset.

This module takes assembled payloads. mini_diag.live and mini_diag.elm handle
discovery, identity, transport and reassembly before calling these decoders.
"""
from __future__ import annotations

import re


class ProtocolError(ValueError):
    """Unsupported request, malformed payload or ambiguous representation."""


# label, byte length, unit, multiplier, offset, pressure basis
# The list is deliberately explicit: new services/PIDs need code and tests.
LIVE_PIDS = {
    0x04: ("Carico calcolato OBD", 1, "%", 100 / 255, 0, None),
    0x05: ("Temperatura refrigerante", 1, "degC", 1, -40, None),
    0x0B: ("Pressione assoluta collettore (MAP)", 1, "kPa", 1, 0, "absolute"),
    0x0C: ("Regime motore", 2, "rpm", 0.25, 0, None),
    0x0D: ("Velocità veicolo", 1, "km/h", 1, 0, None),
    0x0F: ("Temperatura aria aspirata", 1, "degC", 1, -40, None),
    0x10: ("Portata aria MAF", 2, "g/s", 0.01, 0, None),
    0x11: ("Posizione farfalla generica OBD", 1, "%", 100 / 255, 0, None),
    0x33: ("Pressione barometrica", 1, "kPa", 1, 0, "absolute"),
    0x42: ("Tensione modulo di controllo", 2, "V", 0.001, 0, None),
}
BITMAP_PIDS = frozenset((0x00, 0x20, 0x40, 0x60))
READ_PIDS = frozenset(LIVE_PIDS) | BITMAP_PIDS | {0x01}
DTC_MODES = frozenset((0x03, 0x07, 0x0A))


def _byte_int(value: object, field: str) -> int:
    # bool is an int subclass and must not silently become service 01.
    if type(value) is not int or not 0 <= value <= 255:
        raise ProtocolError(f"{field}: intero byte richiesto.")
    return value


def build_request(mode: int, pid: int | None = None) -> str:
    """Return one canonical upper-case command, without CR or transport writes.

    Services 03/07/0A have no PID. Service 01 only permits READ_PIDS.
    A request being allowlisted does NOT prove that the vehicle supports it.
    """
    mode = _byte_int(mode, "mode")
    if mode == 0x01:
        pid = _byte_int(pid, "pid")
        if pid not in READ_PIDS:
            raise ProtocolError("PID non incluso nella whitelist verificata.")
        return f"01{pid:02X}"
    if mode in DTC_MODES and pid is None:
        return f"{mode:02X}"
    raise ProtocolError("Richiesta non consentita: sola lettura, sottoinsieme esplicito.")


def validate_request(command: str) -> str:
    """Accept only the EXACT canonical output of build_request.

    Whitespace, terminators, AT commands, hex prefixes and combined commands are
    rejected rather than sanitised. This is a validator, not a command console.
    """
    if type(command) is not str or not re.fullmatch(r"(?:[0-9A-F]{2}){1,2}", command):
        raise ProtocolError("Formato non canonico o comandi concatenati.")
    mode = int(command[:2], 16)
    pid = int(command[2:], 16) if len(command) == 4 else None
    canonical = build_request(mode, pid)
    if canonical != command:
        raise ProtocolError("Richiesta non canonica.")
    return canonical


def _payload(value: bytes) -> bytes:
    if type(value) is not bytes or not value or len(value) > 1024:
        raise ProtocolError("Payload bytes applicativo non vuoto richiesto (max 1024 byte).")
    return value


def decode_live_payload(payload: bytes) -> dict:
    """Decode one 41-PID application response with exact, unpadded length.

    CAN IDs, PCI, ELM prompts/echo, line numbers and transport padding must be
    removed by an independently tested transport. Multi-ECU responses must never
    be concatenated. The return value deliberately contains no timestamp or ECU
    identity: those must come from the acquisition evidence.
    """
    payload = _payload(payload)
    if len(payload) < 2 or payload[0] != 0x41:
        raise ProtocolError("Attesa una singola risposta positiva 41 PID.")
    pid = payload[1]
    if pid not in READ_PIDS:
        raise ProtocolError("PID risposta non supportato dal decoder.")
    result = {"mode": "01", "pid": f"{pid:02X}", "source": "OBD_J1979",
              "vehicle_support_verified": False}
    if pid in BITMAP_PIDS:
        if len(payload) != 6:
            raise ProtocolError("Bitmap PID: attesi quattro byte dati esatti.")
        mask = int.from_bytes(payload[2:], "big")
        result.update({"label": "PID dichiarati supportati dal rispondente",
                       "supported_pids": [f"{pid + bit + 1:02X}" for bit in range(32)
                                          if mask & (1 << (31 - bit))]})
        return result
    if pid == 0x01:
        if len(payload) != 6:
            raise ProtocolError("Monitor status: attesi quattro byte dati esatti.")
        result.update({"label": "Stato MIL e conteggio DTC memorizzati",
                       "mil_on": bool(payload[2] & 0x80),
                       "stored_dtc_count": payload[2] & 0x7F,
                       "readiness_not_decoded": True})
        return result
    label, length, unit, scale, offset, basis = LIVE_PIDS[pid]
    if len(payload) != length + 2:
        raise ProtocolError(f"PID {pid:02X}: attesi {length} byte dati esatti.")
    raw = int.from_bytes(payload[2:], "big")
    result.update({"label": label, "value": raw * scale + offset, "unit": unit,
                   "pressure_basis": basis})
    if pid == 0x11:
        result["interpretation_limit"] = (
            "Non equivale automaticamente al comando o feedback BMW della farfalla aria, "
            "né alla posizione del pedale acceleratore.")
    if pid == 0x0B:
        result["interpretation_limit"] = (
            "Pressione assoluta; non è il target turbo. Il PID a un byte copre 0-255 kPa, "
            "limite di codifica e non soglia diagnostica del veicolo.")
    return result


def decode_dtc_payload(payload: bytes, mode: int = 0x03, *, layout: str) -> list[str]:
    """Decode SAE J1979 DTCs from ONE already reassembled application payload.

    layout='can_counted': SID, count, exactly count pairs (ISO 15765-4).
    layout='pairs': SID, pairs, optionally trailing zero pairs (legacy layout).
    Layout must be explicitly provided; the function never guesses from bytes.
    No BMW proprietary DDE code or meaning lookup is performed. A bare 483D
    from a report is not a J1979 response and must not be passed to this parser.
    """
    payload = _payload(payload)
    mode = _byte_int(mode, "mode")
    if mode not in DTC_MODES or payload[0] != mode + 0x40:
        raise ProtocolError("Servizio DTC non supportato o risposta non corrispondente.")
    if layout == "can_counted":
        if len(payload) < 2 or len(payload) != 2 + 2 * payload[1]:
            raise ProtocolError("Conteggio DTC CAN non coerente con la lunghezza esatta.")
        data = payload[2:]
    elif layout == "pairs":
        data = payload[1:]
        if len(data) % 2:
            raise ProtocolError("Numero dispari di byte DTC.")
    else:
        raise ProtocolError("Layout esplicito richiesto: can_counted oppure pairs.")
    result = []
    padding_seen = False
    for i in range(0, len(data), 2):
        first, second = data[i:i+2]
        if first == 0 and second == 0:
            if layout == "can_counted":
                raise ProtocolError("Un DTC dichiarato non può essere la coppia di padding 0000.")
            padding_seen = True
            continue
        if padding_seen:
            raise ProtocolError("DTC non nullo dopo padding: payload ambiguo.")
        result.append(f"{'PCBU'[first >> 6]}{(first >> 4) & 3}{first & 15:X}{second:02X}")
    return result


def policy_summary() -> dict:
    """Machine-readable capability contract; transport stays explicitly absent."""
    return {"scope": "offline_codec", "hardware_transport": "not_implemented",
            "live_acquisition": False,
            "commands": sorted(build_request(1, pid) for pid in READ_PIDS)
                        + sorted(build_request(mode) for mode in DTC_MODES),
            "raw_console": False, "ecu_write": False,
            "dtc_clear": False, "actuator_tests": False,
            "manufacturer_specific_diagnostics": False,
            "ecu_checksum_validation": False,
            "note": "Encoder e decoder offline; nessuna comunicazione con la vettura."}
