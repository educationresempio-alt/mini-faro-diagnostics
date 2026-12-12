"""Operator-declared vehicle context for a local recording."""
import re
from datetime import datetime


POWERTRAINS = {"", "Benzina", "Diesel", "GPL", "Metano", "Ibrida", "Ibrida plug-in", "Elettrica", "Altro"}
CLASSES = {"Autovettura", "Commerciale leggero", "Pesante", "Motociclo", "Storico senza OBD-II"}
CLASSIC = "MINI classica"
ELECTRIC = {"Aceman", "MINI Electric / Cooper SE"}


def vehicle_profile(value):
    if value is None:
        return None  # Existing callers and recordings predate vehicle profiles.
    keys = {"id", "model", "model_year", "powertrain", "series_or_engine"}
    if not isinstance(value, dict) or not keys <= value.keys() <= keys | {"make", "vehicle_class"}:
        raise ValueError("Profilo vettura non valido.")
    if not isinstance(value["id"], str) or not re.fullmatch(r"[a-f0-9]{32}", value["id"]):
        raise ValueError("Identificativo del profilo non valido.")
    profile = {"id": value["id"]}
    for key in ("model", "series_or_engine", "make"):
        if key not in value:
            continue
        field = value[key]
        if not isinstance(field, str) or len(field) > 80 or any(not c.isprintable() for c in field):
            raise ValueError("Modello o serie non validi.")
        profile[key] = field.strip()
    if not profile["model"]:
        raise ValueError("Indicare il modello del veicolo.")
    year = value["model_year"]
    if year is not None and (type(year) is not int or not 1886 <= year <= datetime.now().year + 1):
        raise ValueError("Anno modello non valido.")
    power = value["powertrain"]
    if not isinstance(power, str) or power not in POWERTRAINS:
        raise ValueError("Alimentazione non riconosciuta.")
    profile.update(model_year=year, powertrain=power)
    if "vehicle_class" in value:
        kind = value["vehicle_class"]
        if not isinstance(kind, str) or kind not in CLASSES:
            raise ValueError("Categoria del veicolo non riconosciuta.")
        profile["vehicle_class"] = kind
    return profile


def offline_only(vehicle):
    if not vehicle:
        return False
    mini = vehicle.get("make", "").strip().casefold() in {"", "mini"}
    return (vehicle["powertrain"] == "Elettrica" or
            vehicle.get("vehicle_class") in {"Pesante", "Motociclo", "Storico senza OBD-II"} or
            (mini and vehicle["model"] in ELECTRIC | {CLASSIC}))
