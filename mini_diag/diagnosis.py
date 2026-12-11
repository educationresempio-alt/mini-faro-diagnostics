"""Compare observed ranges across confirmed trials and external CSV records."""
from __future__ import annotations

from .intake import GUIDED
from .trace_analysis import analyze

COMPATIBLE = {"10": ("g/s", "not_applicable"), "0B": ("kPa", "absolute"),
              "33": ("kPa", "absolute"), "0C": ("rpm", "not_applicable"),
              "05": ("°C", "not_applicable"), "0F": ("°C", "not_applicable"),
              "11": ("%", "not_applicable"), "45": ("%", "not_applicable"),
              "2C": ("%", "not_applicable"), "2D": ("%", "not_applicable")}


def compare_trial(live, identifiers, source):
    if len(identifiers) != len(GUIDED) or len(set(identifiers)) != len(GUIDED):
        raise ValueError("Occorrono cinque registrazioni distinte per il confronto guidato.")
    stages = []
    for profile, ident in zip(GUIDED, identifiers):
        report = analyze(live.trace_bytes(ident))
        vehicle_id = (report.get("vehicle") or {}).get("id")
        if stages and vehicle_id != stages[0]["vehicle_id"]:
            raise ValueError("Le registrazioni appartengono a profili vettura diversi.")
        markers = report["profiles"]
        if not (report["closed"] and markers and markers[-1].get("complete") and
                markers[-1]["guided"] and markers[-1]["profile"] == profile and markers[-1]["source"] == source):
            raise ValueError("Registrazione guidata incompleta o fase/ECU diversa: " + profile)
        if stages and markers[-1]["utc"] <= stages[-1]["utc"]:
            raise ValueError("Le fasi devono essere eseguite nell’ordine indicato.")
        page = report["ecus"][source]
        capture = page["capture"]
        stats = capture["series_stats"]
        rpm = stats.get("0C")
        notes = []
        if profile == "keyon" and (not rpm or rpm["max"] != 0):
            notes.append("Questa registrazione non conferma motore spento per tutta la fase.")
        if profile == "cold" and (not rpm or not rpm["max"]):
            notes.append("L’avviamento non risulta nei campioni salvati.")
        if profile in {"idle", "warm"} and (not rpm or rpm["min"] == 0):
            notes.append("Regime mancante o motore fermo durante la prova al minimo.")
        stages.append({"phase": profile, "trace": ident, "vehicle_id": vehicle_id, "utc": markers[-1]["utc"],
                       "stats": stats, "maf_variability": capture["maf_variability"],
                       "supply": report["supply_checks"], "notes": notes})
    a, b = stages[3]["stats"], stages[4]["stats"]
    context = (not (stages[3]["notes"] or stages[4]["notes"]) and
               all(a.get(pid) and b.get(pid) and abs(a[pid]["median"]-b[pid]["median"]) <= threshold
                   for pid, threshold in (("0C", 50), ("05", 5), ("0B", 2))))
    repeats = context and all(s.get("10") and s["10"]["count"] >= 20 and s["10"]["max"]-s["10"]["min"] >= 5
                              for s in (a, b))
    return {"source": source, "stages": stages, "comparable_idle_warm": context,
            "repeated_maf_spread": repeats,
            "method": "Confronto descrittivo. Minimo e caldo sono comparabili qui se le mediane differiscono al massimo di "
                      "50 rpm, 5 °C e 2 kPa. Il flag MAF richiede almeno 20 campioni e un’escursione di 5 g/s in entrambe le fasi. "
                      "Sono criteri di confronto, non limiti del costruttore."}


def compare_external(report, source, pid, session, key):
    if pid not in COMPATIBLE:
        raise ValueError("Parametro standard non disponibile per il confronto.")
    if session.get("source", {}).get("exporter") not in {"bimmerlink", "car-scanner"}:
        raise ValueError("Selezionare un archivio importato come BimmerLink o Car Scanner.")
    signal = next((s for s in session["signals"] if s["key"] == key), None)
    if not signal or (signal["unit"], signal["pressure_basis"]) != COMPATIBLE[pid]:
        raise ValueError("Le unità o il riferimento della pressione non coincidono. Verificare il mapping.")
    measured = report["ecus"].get(source, {}).get("series_stats", {}).get(pid)
    external = session["summary"].get(key)
    if not measured or not external or not external["count"]:
        raise ValueError("Mancano campioni confrontabili.")
    return {"ecu": source, "pid": pid, "external_signal": signal["label"],
            "exporter": session["source"]["exporter"], "unit": signal["unit"],
            "pressure_basis": signal["pressure_basis"], "veepeak": measured, "external": external,
            "method": "Confronto descrittivo di registrazioni indipendenti. Nessuna sincronizzazione tra i due file. "
                      "Valido per la stessa grandezza e condizioni di prova comparabili."}
