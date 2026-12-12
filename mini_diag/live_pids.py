"""Read-only J1979 CAN profile. Data bytes are already reassembled for one ECU."""
from __future__ import annotations

import re

from .obd_readonly import LIVE_PIDS, DTC_MODES, ProtocolError, decode_live_payload, decode_dtc_payload

BASES = frozenset(range(0, 256, 32))
# Documented data IDs. Bitmaps and the positive reply gate every data request.
DATA_PIDS = frozenset(bytes.fromhex("""
01 02 03 04 05 06 07 08 09 0A 0B 0C 0D 0E 0F 10 11 12 13 14 15 16 17 18 19 1A 1B 1C 1D 1E 1F
21 22 23 24 25 26 27 28 29 2A 2B 2C 2D 2E 2F 30 31 32 33 34 35 36 37 38 39 3A 3B 3C 3D 3E 3F
41 42 43 44 45 46 47 48 49 4A 4B 4C 4D 4E 4F 50 51 52 53 54 55 56 57 58 59 5A 5B 5C 5D 5E 5F
61 62 63 64 65 66 67 68 69 6A 6B 6C 6D 6E 6F 70 71 72 73 74 75 76 77 78 79 7A 7B 7C 7D 7E 7F
81 82 83 84 85 86 87 88 89 8A 8B 8C 8D 8E 8F 90 91 92 93 94 95 96 97 98 99 9A 9B 9C 9D 9E 9F
A1 A2 A3 A4 A5 A6 A7 A8 A9 AA AB AC AE AF B0 B1 B2 B3 B4 B5 B6 B7 B8 B9 BA BB BC BD BE BF
C1 C2 C3 C4 C5 C6 C7 C8 C9 CB CC CD CE CF D0 D1 D2 D3 D4 D5 D6 D7 D8 D9 DA DC
"""))
# Service 06 reads an ECU-advertised monitor ID, including manufacturer-defined
# monitors. The unit/scaling ID and raw bounds travel in each returned record.
MONITOR_IDS = frozenset(range(1, 256)) - BASES
# Likewise service 09 reads an advertised information record, never a DID or memory address.
INFO_PIDS = frozenset(range(1, 256)) - BASES
FOCUS = (0x0C, 0x70, 0x6A, 0x6C, 0x0B, 0x71, 0x11, 0x4C, 0x72, 0x74,
         0x45, 0x33, 0x04, 0x10, 0x0D, 0x05, 0x0F, 0x23, 0x42, 0x61, 0x62, 0x63,
         0x03, 0x06, 0x07, 0x08, 0x09)
# length, label, unit, multiplier, divisor, offset
SCALARS = {
    0x0A: (1, "Pressione carburante relativa", "kPa", 3, 1, 0),
    0x0E: (1, "Anticipo accensione", "°", 1, 2, -64),
    0x1F: (2, "Tempo dall’avvio", "s", 1, 1, 0),
    0x21: (2, "Distanza con MIL accesa", "km", 1, 1, 0),
    0x22: (2, "Pressione rail rispetto al collettore", "kPa", 79, 1000, 0),
    0x23: (2, "Pressione relativa rail", "kPa", 10, 1, 0),
    0x2C: (1, "Comando EGR", "%", 100, 255, 0),
    0x2D: (1, "Errore EGR", "%", 100, 128, -100),
    0x2E: (1, "Comando spurgo vapori", "%", 100, 255, 0),
    0x2F: (1, "Livello carburante", "%", 100, 255, 0),
    0x30: (1, "Cicli di riscaldamento dalla cancellazione", "cicli", 1, 1, 0),
    0x31: (2, "Distanza dalla cancellazione DTC", "km", 1, 1, 0),
    0x43: (2, "Carico assoluto", "%", 100, 255, 0),
    0x44: (2, "Rapporto di equivalenza comandato", "λ", 1, 32768, 0),
    0x45: (1, "Posizione relativa farfalla", "%", 100, 255, 0),
    0x46: (1, "Temperatura ambiente", "°C", 1, 1, -40),
    0x47: (1, "Posizione assoluta farfalla B", "%", 100, 255, 0),
    0x48: (1, "Posizione assoluta farfalla C", "%", 100, 255, 0),
    0x49: (1, "Posizione pedale D", "%", 100, 255, 0),
    0x4A: (1, "Posizione pedale E", "%", 100, 255, 0),
    0x4B: (1, "Posizione pedale F", "%", 100, 255, 0),
    0x4C: (1, "Comando attuatore farfalla OBD", "%", 100, 255, 0),
    0x4D: (2, "Tempo di funzionamento con MIL", "min", 1, 1, 0),
    0x4E: (2, "Tempo dalla cancellazione DTC", "min", 1, 1, 0),
    0x52: (1, "Percentuale etanolo", "%", 100, 255, 0),
    0x53: (2, "Pressione assoluta vapori", "kPa", 1, 200, 0),
    0x59: (2, "Pressione assoluta rail", "kPa", 10, 1, 0),
    0x5A: (1, "Posizione relativa pedale", "%", 100, 255, 0),
    0x5B: (1, "Carica batteria ibrida", "%", 100, 255, 0),
    0x5C: (1, "Temperatura olio", "°C", 1, 1, -40),
    0x5E: (2, "Portata carburante", "L/h", 1, 20, 0),
    0x61: (1, "Coppia richiesta dal conducente", "%", 1, 1, -125),
    0x62: (1, "Coppia motore effettiva", "%", 1, 1, -125),
    0x63: (2, "Coppia di riferimento", "N·m", 1, 1, 0),
    0xA6: (4, "Contachilometri", "km", 1, 10, 0),
}
PAIRS = {0x70: "Pressione di sovralimentazione", 0x71: "Geometria variabile",
         0x72: "Wastegate", 0x6A: "Farfalla aria diesel", 0x6C: "Attuatore farfalla"}
INFO_NAMES = {2: "VIN", 4: "CAL ID", 6: "CVN", 8: "Contatori in uso, accensione comandata",
              10: "Nome centralina", 11: "Contatori in uso, accensione per compressione"}
SENSOR_GROUPS = {
    # Each field has a support bit in byte A, in the same order as the data fields.
    # label, number of bytes, divisor, offset, unit, signed
    0x66: [(f"Portata aria MAF {b}", 2, 32, 0, "g/s", False) for b in "AB"],
    0x67: [(f"Temperatura refrigerante {b}", 1, 1, -40, "°C", False) for b in "12"],
    0x68: [(f"Temperatura aspirazione {b}/{s}", 1, 1, -40, "°C", False) for b in "12" for s in "123"],
    0x6F: [(f"Pressione assoluta ingresso compressore {b}", 1, 1, 0, "kPa", False) for b in "AB"],
    0x73: [(f"Pressione gas di scarico banco {b}", 2, 100, 0, "kPa", False) for b in "12"],
    0x77: [(f"Temperatura aria di sovralimentazione {b}/{s}", 1, 1, -40, "°C", False) for b in "12" for s in "12"],
    0x7C: [(f"Temperatura DPF {b} {s}", 2, 10, -40, "°C", False) for b in "12" for s in ("ingresso", "uscita")],
}
for pid, bank in ((0x75, "A"), (0x76, "B")):
    SENSOR_GROUPS[pid] = [(f"Temperatura {part} {bank} {side}", width, divisor, -40, "°C", False)
                          for part, width, divisor in (("compressore", 1, 1), ("turbina", 2, 10))
                          for side in ("ingresso", "uscita")]
for pid, bank in ((0x78, 1), (0x79, 2)):
    SENSOR_GROUPS[pid] = [(f"Temperatura gas di scarico {bank}/{n}", 2, 10, -40, "°C", False) for n in range(1, 5)]
for pid, bank in ((0x7A, 1), (0x7B, 2)):
    SENSOR_GROUPS[pid] = [(f"Pressione DPF {bank} {part}", 2, 100, 0, "kPa", part == "differenziale")
                          for part in ("differenziale", "ingresso", "uscita")]

# ISO/SAE unit-and-scaling IDs used for monitor tests. Unknown encodings stay raw.
MONITOR_SCALE = {
    0x01: (1, ""), 0x02: (0.1, ""), 0x03: (0.01, ""), 0x04: (0.001, ""),
    0x07: (0.25, "rpm"), 0x08: (0.01, "km/h"), 0x09: (1, "km/h"),
    0x0B: (0.001, "V"), 0x0C: (0.01, "V"), 0x10: (1, "ms"), 0x11: (100, "ms"),
    0x12: (1, "s"), 0x14: (1, "Ω"), 0x16: (0.1, "°C"), 0x17: (0.01, "kPa"),
    0x19: (0.079, "kPa"), 0x1A: (1, "kPa"), 0x1B: (10, "kPa"),
    0x22: (1, "Hz"), 0x24: (1, "conteggi"), 0x25: (1, "km"), 0x27: (0.01, "g/s"),
    0x28: (1, "g/s"), 0x2F: (0.01, "%"), 0x34: (1, "min"),
    0x81: (1, ""), 0x82: (0.1, ""), 0x83: (0.01, ""), 0x84: (0.001, ""),
    0x8B: (0.001, "V"), 0x90: (1, "ms"), 0x96: (0.1, "°C"),
    0x99: (0.1, "kPa"), 0xAF: (0.01, "%"), 0xFC: (0.01, "kPa"), 0xFD: (0.001, "kPa"),
}


def exact(data, count):
    if len(data) != count:
        raise ProtocolError(f"Lunghezza inattesa: ricevuti {len(data)} byte dati, attesi {count}.")


def bitmap(base, data):
    exact(data, 4)
    mask = int.from_bytes(data, "big")
    return [base + n + 1 for n in range(32) if base + n + 1 < 256 and mask & (1 << (31-n))]


def value(label, number, unit=""):
    return {"label": label, "value": number, "unit": unit}


def readiness(data, cycle=False):
    exact(data, 4)
    a, b, c, d = data
    diesel = bool(b & 8)
    monitors = []
    def add(name, supported, incomplete):
        if cycle:
            monitors.append({"test": name, "abilitato": bool(supported),
                             "completo": not bool(incomplete) if supported else None})
        elif supported:
            monitors.append({"test": name, "completo": not bool(incomplete)})
        else:
            monitors.append({"test": name, "supportato": False, "completo": None})
    for i, name in enumerate(("Mancate accensioni", "Sistema carburante", "Componenti generali")):
        add(name, b & (1 << i), b & (16 << i))
    names = (("Catalizzatore NMHC", "Post-trattamento NOx/SCR", None, "Sovralimentazione",
              None, "Sensore gas di scarico", "Filtro particolato", "EGR/VVT") if diesel else
             ("Catalizzatore", "Catalizzatore riscaldato", "Vapori carburante", "Aria secondaria",
              "Refrigerante A/C", "Sonda ossigeno", "Riscaldatore sonda", "EGR/VVT"))
    for i, name in enumerate(names):
        if name:
            add(name, c & (1 << i), d & (1 << i))
    result = {"accensione": "compressione" if diesel else "comandata", "monitor": monitors}
    if not cycle:
        result.update(MIL=bool(a & 128), DTC_memorizzati=a & 127)
    return result


def monitor_status(since_clear, current_cycle):
    """PID 01 advertises support; PID 41 reports enablement this cycle."""
    since_clear = since_clear or {}
    current_cycle = current_cycle or {}
    support = {m["test"]: m for m in since_clear.get("monitor", [])}
    cycle = {m["test"]: m for m in current_cycle.get("monitor", [])}
    if since_clear and since_clear.get("accensione") != current_cycle.get("accensione") and current_cycle:
        cycle = {}
    result = []
    for name in dict.fromkeys([*support, *cycle]):
        base, current = support.get(name, {}), cycle.get(name, {})
        supported = base.get("supportato", True) if base else None
        if supported is False:
            baseline, now = "non supportato", "non supportato"
            if current.get("abilitato") is True:
                now = "discordanza PID 01/41"
        else:
            baseline = ("completato" if base["completo"] else "incompleto") if supported else "non disponibile"
            if current.get("abilitato") is True:
                now = "completato" if current["completo"] else "incompleto"
            elif current.get("abilitato") is False:
                now = "non abilitato nel ciclo" if supported else "supporto non determinato"
            else:
                now = "non disponibile"
        result.append({"monitor": name, "dalla_cancellazione": baseline, "ciclo_corrente": now})
    return result


def measured(pid, data):
    if pid == 0x03:
        exact(data, 2)
        states = {1: "Anello aperto, riscaldamento", 2: "Anello chiuso",
                  4: "Anello aperto, carico o decelerazione", 8: "Anello aperto, guasto rilevato",
                  16: "Anello chiuso, anomalia nel feedback"}
        signals = []
        for system, status in enumerate(data, 1):
            label = f"Regolazione carburante, sistema {system}"
            if status in states:
                signals.append(value(label, states[status]))
            elif status:
                signals.append({**value(label, f"0x{status:02X}"), "quality": "Stato non interpretabile"})
        return signals
    if 0x06 <= pid <= 0x09:
        exact(data, 1)
        bank = 1 if pid < 8 else 2
        term = "breve" if pid % 2 == 0 else "lungo"
        return [value(f"Correttore carburante banco {bank}, {term} termine", (data[0]-128)*100/128, "%")]
    if 0x14 <= pid <= 0x1B:
        exact(data, 2)
        result = [value("Tensione sonda ossigeno", data[0] / 200, "V")]
        if data[1] != 255:
            result.append(value("Correttore carburante breve termine", (data[1]-128)*100/128, "%"))
        return result
    if 0x24 <= pid <= 0x2B or 0x34 <= pid <= 0x3B:
        exact(data, 4)
        ratio = int.from_bytes(data[:2], "big") / 32768
        output = int.from_bytes(data[2:], "big")
        field = value("Tensione sonda", output / 8192, "V") if pid < 0x30 else value("Corrente sonda", output/256-128, "mA")
        return [value("Rapporto di equivalenza sonda ossigeno", ratio, "λ"), field]
    if 0x3C <= pid <= 0x3F:
        exact(data, 2)
        return [value("Temperatura catalizzatore", int.from_bytes(data, "big")/10-40, "°C")]
    if pid in SENSOR_GROUPS:
        fields = SENSOR_GROUPS[pid]
        exact(data, 1 + sum(f[1] for f in fields))
        result, offset = [], 1
        for i, (label, size, div, shift, unit, signed) in enumerate(fields):
            if data[0] & (1 << i):
                raw = int.from_bytes(data[offset:offset+size], "big", signed=signed)
                result.append(value(label, raw / div + shift, unit))
            offset += size
        return result
    if pid in LIVE_PIDS:
        sample = decode_live_payload(bytes([0x41, pid]) + data)
        return [value(sample["label"], sample["value"], {"degC": "°C"}.get(sample["unit"], sample["unit"]))]
    if pid in SCALARS:
        size, label, unit, mul, div, offset = SCALARS[pid]
        exact(data, size)
        return [value(label, int.from_bytes(data, "big") * mul / div + offset, unit)]
    if pid == 0x74:
        exact(data, 5)
        return [value("Regime turbina " + bank, int.from_bytes(data[1+2*i:3+2*i], "big") * 10, "rpm")
                for i, bank in enumerate("AB") if data[0] & (1 << i)]
    if pid in PAIRS:
        boost = pid == 0x70
        status_present = pid in {0x70, 0x71}
        exact(data, 10 if boost else 6 if status_present else 5)
        step, unit = (2, "kPa") if boost else (1, "%")
        signals = []
        for i, bank in enumerate("AB"):
            flags = data[0] >> ((3 if status_present else 2) * i)
            status = (data[-1] >> (2*i)) & 3 if status_present and flags & 4 else None
            if status is not None:
                signals.append(value(f"{PAIRS[pid]} {bank} · regolazione",
                                     ("riservato", "anello aperto", "anello chiuso", "guasto segnalato")[status]))
            pair = []
            for j, role in enumerate(("richiesta", "posizione relativa" if pid in {0x6A, 0x6C} else "effettiva")):
                if flags & (1 << j):
                    start = 1 + (2*i + j)*step
                    raw = int.from_bytes(data[start:start+step], "big")
                    v = raw / 32 if boost else raw * 100 / 255
                    pair.append(v)
                    reading = value(f"{PAIRS[pid]} {bank} · {role}", v, unit)
                    if status == 3:
                        reading["quality"] = "dato segnalato inaffidabile dalla ECU"
                    signals.append(reading)
            if len(pair) == 2 and status != 3:
                signals.append(value(f"{PAIRS[pid]} {bank} · scarto effettiva − richiesta",
                                     pair[1]-pair[0], "kPa" if boost else "punti %"))
        return signals
    return []


def info(pid, data):
    if not data:
        raise ProtocolError("Informazione veicolo vuota.")
    count, records = data[0], data[1:]
    if pid in {2, 4, 6, 10}:
        width = {2: 17, 4: 16, 6: 4, 10: 20}[pid]
        if not count or len(records) != width * count or (pid in {2, 10} and count != 1):
            raise ProtocolError("Numero o lunghezza dei record identificativi incoerente.")
        values = []
        for offset in range(0, len(records), width):
            item = records[offset:offset+width]
            if pid == 6:
                values.append(item.hex().upper())
            else:
                item = item.strip(b"\x00 ")
                if pid == 10:
                    # CAN capture: ECM<NUL>-EngineControl. Normalize only the acronym separator.
                    item = re.sub(rb"^([A-Z0-9]{2,4})\x00+(-[A-Za-z0-9])", rb"\1\2", item)
                if not item or not all(32 <= x <= 126 for x in item):
                    raise ProtocolError("Identificativo ASCII non valido.")
                text = item.decode("ascii")
                if pid == 2 and (len(text) != 17 or any(c not in "ABCDEFGHJKLMNPRSTUVWXYZ0123456789" for c in text)):
                    raise ProtocolError("Formato VIN non valido.")
                values.append(text)
        return values
    if pid in {8, 11}:
        exact(records, 2*count)
        return [int.from_bytes(records[i:i+2], "big") for i in range(0, len(records), 2)]
    return {"record_hex": data.hex(" ").upper()}


def decode(mode, pid, payload):
    if payload[:1] == b"\x7f":
        if len(payload) == 3 and payload[1] == mode:
            raise ProtocolError(f"Risposta negativa ECU (NRC {payload[2]:02X}).")
        raise ProtocolError("Risposta negativa non correlata.")
    if not payload or payload[0] != mode + 0x40:
        raise ProtocolError("Servizio risposta inatteso.")
    if mode in DTC_MODES:
        return {"codes": decode_dtc_payload(payload, mode, layout="can_counted")}
    if len(payload) < 3 or payload[1] != pid:
        raise ProtocolError("PID risposta inatteso o vuoto.")
    data = payload[2:]
    if mode == 2:
        if data[0] != 0:
            raise ProtocolError("Numero freeze frame inatteso.")
        data = data[1:]
    if pid in BASES:
        return {"supports": bitmap(pid, data)}
    if mode == 6:
        if len(payload) < 10 or (len(payload) - 1) % 9:
            raise ProtocolError("Record monitor incompleto.")
        tests = []
        for i in range(1, len(payload), 9):
            mid, tid, scale = payload[i:i+3]
            if mid != pid:
                raise ProtocolError("MID non corrispondente.")
            words = [payload[j:j+2] for j in (i+3, i+5, i+7)]
            test = {"MID": f"{mid:02X}", "TID": f"{tid:02X}", "UASID": f"{scale:02X}",
                    **dict(zip(("valore_hex", "min_hex", "max_hex"), (w.hex().upper() for w in words)))}
            if not any(b for w in words for b in w):
                test["esito"] = "monitor non completato"
            elif scale in MONITOR_SCALE:
                mul, unit = MONITOR_SCALE[scale]
                offset = -40 if scale == 0x16 else 0
                result, low, high = [int.from_bytes(w, "big", signed=scale >= 0x80)*mul + offset for w in words]
                test.update(valore=result, minimo=low, massimo=high, unita=unit)
                if low <= high:
                    test["esito"] = "entro i limiti ECU" if low <= result <= high else "fuori dai limiti ECU"
                else:
                    test["esito"] = "limiti incoerenti"
            else:
                test["esito"] = "scala non interpretata"
            tests.append(test)
        return {"test": tests}
    if mode == 9:
        return {"label": INFO_NAMES.get(pid, f"InfoType {pid:02X}"), "records": info(pid, data)}
    if not data:
        raise ProtocolError("Nessun byte dati.")
    if pid in {1, 0x41}:
        return {"readiness": readiness(data, cycle=pid == 0x41)}
    if pid == 2:
        exact(data, 2)
        return {"freeze_dtc": decode_dtc_payload(b"\x43"+data, 3, layout="pairs")}
    return {"signals": measured(pid, data), "raw": data.hex(" ").upper()}
