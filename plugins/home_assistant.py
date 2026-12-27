"""
Plugin Home Assistant pour JARVIS (version française).

Pilote les lumières, interrupteurs, scènes et scripts de Home Assistant
par leur nom, et lit les températures. Configuration dans
config/home_assistant.json :

    {
      "url": "http://192.168.1.50:8123",
      "token": "VOTRE_JETON_LONGUE_DUREE"
    }

Le jeton se crée dans Home Assistant : avatar → Sécurité →
Jetons d'accès longue durée → Créer un jeton.
"""

import json
import unicodedata
import urllib.request
from pathlib import Path

PLUGIN = {
    "name": "home_assistant",
    "description": (
        "Pilote la maison connectée Home Assistant : lumières (allumer, "
        "éteindre, luminosité), interrupteurs, ventilateurs, volets et stores "
        "(ouvrir, fermer), climatisation et chauffage (température cible), "
        "serrures (verrouiller, déverrouiller), aspirateur robot, lecteur "
        "multimédia (lecture, pause, volume), scènes et scripts, et lecture "
        "des capteurs (température, humidité, batterie). Phrases déclencheuses : "
        "« Allume la lumière du salon », « Mets la lumière à 50 pour cent », "
        "« Ferme les volets », « Mets la clim à 22 », « Verrouille la porte », "
        "« Lance l'aspirateur », « Mets pause », « Quelle température dans la "
        "chambre ? », « Liste mes appareils ». Utilise cet outil dès que "
        "l'utilisateur parle d'une pièce ou d'un appareil de la maison."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "on, off, toggle, ouvrir, fermer, verrouiller, deverrouiller, lecture, pause, temperature, humidite, batterie ou liste",
            },
            "value": {
                "type": "NUMBER",
                "description": "Valeur numérique si précisée : luminosité en pour cent, température cible, volume en pour cent.",
            },
            "name": {
                "type": "STRING",
                "description": (
                    "Nom de la pièce ou de l'appareil, par exemple salon, "
                    "cuisine, chambre. Vide pour toutes les températures."
                ),
            },
        },
        "required": ["action"],
    },
}

_CONFIG = Path(__file__).resolve().parent.parent / "config" / "home_assistant.json"


def _norm(text):
    text = unicodedata.normalize("NFKD", (text or "").lower())
    return "".join(c for c in text if not unicodedata.combining(c))


def _api(path, payload=None):
    cfg = json.loads(_CONFIG.read_text(encoding="utf-8"))
    url = cfg["url"].rstrip("/") + path
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "Authorization": "Bearer " + cfg["token"],
            "Content-Type": "application/json",
        },
        method="POST" if payload is not None else "GET",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        body = resp.read()
        return json.loads(body) if body else []


def _find(states, name, domains):
    wanted = _norm(name)
    best = None
    for state in states:
        entity = state["entity_id"]
        domain = entity.split(".")[0]
        if domain not in domains:
            continue
        friendly = _norm(state.get("attributes", {}).get("friendly_name", ""))
        slug = _norm(entity.split(".", 1)[1].replace("_", " "))
        if wanted and (wanted in friendly or wanted in slug):
            if best is None or len(friendly) < len(best[1]):
                best = (state, friendly)
    return best[0] if best else None


def run(parameters, player=None, session_memory=None):
    try:
        if not _CONFIG.exists():
            return (
                "Home Assistant n'est pas configuré. Créez le fichier "
                "config/home_assistant.json avec l'adresse et le jeton, "
                "comme expliqué dans le README."
            )
        action = (parameters.get("action") or "").lower()
        name = parameters.get("name") or ""
        states = _api("/api/states")

        if action == "liste":
            names = []
            for state in states:
                if state["entity_id"].split(".")[0] in ("light", "switch", "scene", "script", "fan", "cover", "climate", "lock", "vacuum", "media_player"):
                    names.append(state.get("attributes", {}).get("friendly_name", state["entity_id"]))
            return "Appareils pilotables : " + ", ".join(sorted(set(names))[:40]) + "."

        if action in ("temperature", "humidite", "batterie"):
            classe = {"temperature": "temperature", "humidite": "humidity",
                      "batterie": "battery"}[action]
            unite = {"temperature": "degrés", "humidite": "pour cent d'humidité",
                     "batterie": "pour cent de batterie"}[action]
            temps = []
            for state in states:
                attrs = state.get("attributes", {})
                if attrs.get("device_class") != classe:
                    continue
                friendly = attrs.get("friendly_name", state["entity_id"])
                if name and _norm(name) not in _norm(friendly):
                    continue
                temps.append(f"{friendly} : {state['state']} {unite}")
            if not temps:
                return f"Je ne trouve pas de capteur {action} correspondant."
            return ". ".join(temps[:8]) + "."

        domains = ["light", "switch", "scene", "script", "fan", "cover", "climate", "lock", "vacuum", "media_player"]
        target = _find(states, name, domains)
        if target is None:
            return f"Je ne trouve pas d'appareil nommé {name} dans Home Assistant."
        entity = target["entity_id"]
        domain = entity.split(".")[0]
        friendly = target.get("attributes", {}).get("friendly_name", entity)
        services = {
            "on": "turn_on", "off": "turn_off", "toggle": "toggle",
            "ouvrir": "open_cover", "fermer": "close_cover",
            "verrouiller": "lock", "deverrouiller": "unlock",
            "lecture": "media_play", "pause": "media_pause",
        }
        service = services.get(action)
        if service is None:
            return "Action inconnue."
        if domain in ("scene", "script"):
            service = "turn_on"
        if domain == "vacuum" and action == "on":
            service = "start"
        if domain == "vacuum" and action == "off":
            service = "return_to_base"
        payload = {"entity_id": entity}
        value = parameters.get("value")
        if value is not None and domain == "light" and service == "turn_on":
            payload["brightness_pct"] = int(value)
        if value is not None and domain == "climate":
            service = "set_temperature"
            payload["temperature"] = float(value)
        if value is not None and domain == "media_player":
            service = "volume_set"
            payload["volume_level"] = max(0.0, min(1.0, float(value) / 100))
        _api(f"/api/services/{domain}/{service}", payload)
        return f"C'est fait pour {friendly}."
    except Exception as exc:
        return f"Home Assistant n'a pas répondu : {exc}"
