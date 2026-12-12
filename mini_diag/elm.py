"""Strict ELM command channel and ISO 15765-4 response reassembly."""
from __future__ import annotations

import re
import time

from .live_pids import BASES, DATA_PIDS, INFO_PIDS, MONITOR_IDS
from .obd_readonly import DTC_MODES, ProtocolError

ADAPTER = frozenset({"ATZ", "ATI", "ATE0", "ATL0", "ATS1", "ATH1", "ATD0",
                     "ATCAF1", "ATCFC1", "ATAL", "ATM0", "ATTP0", "ATDPN", "ATRV"})


def read_command(mode, pid=None):
    if type(mode) is not int or (pid is not None and type(pid) is not int):
        raise ProtocolError("Servizio o identificativo non valido.")
    if mode in DTC_MODES and pid is None:
        return f"{mode:02X}"
    catalogs = {1: DATA_PIDS, 2: DATA_PIDS, 6: MONITOR_IDS, 9: INFO_PIDS}
    if mode not in catalogs or pid is None or pid not in (catalogs[mode] | BASES):
        raise ProtocolError("Lettura fuori dal catalogo.")
    return f"{mode:02X}{pid:02X}" + ("00" if mode == 2 else "")


class ELM:
    def __init__(self, stream, cancel, record, interval=0.25):
        self.stream, self.cancel, self.record, self.interval = stream, cancel, record, interval
        self.last = 0.0
        self.received_utc = None

    def adapter(self, command, timeout=4):
        if type(command) is not str or command not in ADAPTER:
            raise ProtocolError("Configurazione adattatore sconosciuta.")
        return self._exchange(command, timeout)

    def read(self, mode, pid=None, timeout=4):
        return self._exchange(read_command(mode, pid), timeout)

    def _exchange(self, command, timeout):
        self.received_utc = None
        if self.cancel.wait(max(0, self.last + self.interval - time.monotonic())):
            raise InterruptedError("Acquisizione interrotta.")
        data = bytearray()
        started = time.monotonic()
        result = "incompleta"
        try:
            self.stream.sendall(command.encode("ascii") + b"\r")
            while time.monotonic() - started < timeout:
                if self.cancel.is_set():
                    raise InterruptedError("Acquisizione interrotta.")
                try:
                    chunk = self.stream.recv(2048)
                except TimeoutError:
                    continue
                if not chunk:
                    raise ConnectionError("Collegamento Bluetooth chiuso.")
                data.extend(chunk)
                if len(data) > 32768:
                    raise ProtocolError("Risposta dell’adattatore troppo lunga.")
                if b">" in data:
                    raw, tail = bytes(data).split(b">", 1)
                    if tail.strip(b"\r\n ") or any(b not in (10, 13) and not 32 <= b <= 126 for b in raw):
                        raise ProtocolError("Prompt o caratteri ELM non validi.")
                    lines = [s.strip().upper() for s in raw.decode("ascii").splitlines()]
                    result = "completa"
                    return [s for s in lines if s and s != command]
            raise TimeoutError("Tempo di risposta OBD scaduto. È possibile riconnettersi.")
        finally:
            self.last = time.monotonic()
            self.received_utc = self.record(command, bytes(data), result, round((self.last - started) * 1000))


def can_payloads(lines, protocol):
    """Return {responder: [exact application payloads]} and rejected observations."""
    if protocol not in {"6", "7", "8", "9"}:
        raise ProtocolError("Il profilo MINI richiede ISO 15765-4 CAN con header verificabili.")
    extended = protocol in {"7", "9"}
    complete, pending, bad = {}, {}, {}
    for original in lines:
        line = original.removeprefix("SEARCHING...").strip()
        if not line:
            continue
        if line == "NO DATA":
            return {}, {"ELM": "Nessuna risposta OBD"}
        fields = line.split()
        if extended and len(fields) >= 5 and all(re.fullmatch("[0-9A-F]{2}", x) for x in fields[:4]):
            fields = ["".join(fields[:4]), *fields[4:]]
        header = fields[0]
        if not re.fullmatch("18DAF1[0-9A-F]{2}" if extended else "7E[89A-F]", header):
            if re.fullmatch("[0-9A-F]{3}|[0-9A-F]{8}", header):
                continue  # unrelated CAN traffic
            return {}, {"ELM": "Risposta dell’adattatore non utilizzabile: " + line[:100]}
        try:
            if not 2 <= len(fields) <= 9 or not all(re.fullmatch("[0-9A-F]{2}", x) for x in fields[1:]):
                raise ProtocolError("Formato CAN non valido.")
            data = bytes.fromhex(" ".join(fields[1:]))
            frame, nibble = divmod(data[0], 16)
            if frame == 0:
                if header in pending or not 1 <= nibble <= len(data) - 1:
                    raise ProtocolError("Lunghezza ISO-TP incoerente.")
                complete.setdefault(header, []).append(data[1:1+nibble])
            elif frame == 1:
                if header in pending or len(data) != 8:
                    raise ProtocolError("Primo frame ISO-TP incompleto o sovrapposto.")
                size = (nibble << 8) | data[1]
                if size <= 7:
                    raise ProtocolError("Lunghezza multiframe ISO-TP non valida.")
                pending[header] = [size, 1, bytearray(data[2:])]
            elif frame == 2:
                if header not in pending or nibble != pending[header][1]:
                    raise ProtocolError("Sequenza ISO-TP interrotta.")
                size, sequence, buf = pending[header]
                if len(data) - 1 < min(size - len(buf), 7):
                    raise ProtocolError("Frame consecutivo ISO-TP incompleto.")
                buf.extend(data[1:])
                if len(buf) >= size:
                    complete.setdefault(header, []).append(bytes(buf[:size]))
                    del pending[header]
                else:
                    pending[header][1] = (sequence + 1) % 16
            else:
                raise ProtocolError("Tipo frame ISO-TP inatteso.")
        except ProtocolError as exc:
            bad[header] = str(exc)
    for header in pending:
        bad[header] = "Risposta ISO-TP incompleta."
    for header in bad:
        complete.pop(header, None)
    return complete, bad
