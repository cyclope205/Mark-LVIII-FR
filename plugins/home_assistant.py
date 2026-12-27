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
        "Pilote la maison connectée Home Assistant : allumer ou éteindre une "
        "lumière, un interrupteur, lancer une scène ou un script, lire les "
        "températures. Phrases déclencheuses : « Allume la lumière du salon », "
        "« Éteins la cuisine », « Lance la scène soirée », « Quelle température "
        "dans la chambre ? ». Utilise cet outil dès que l'utilisateur parle "
        "d'une pièce, d'une lumière ou d'un appareil de la maison."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "on, off, toggle, temperature ou liste",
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
                if state["entity_id"].split(".")[0] in ("light", "switch", "scene", "script", "fan"):
                    names.append(state.get("attributes", {}).get("friendly_name", state["entity_id"]))
            return "Appareils pilotables : " + ", ".join(sorted(set(names))[:40]) + "."

        if action == "temperature":
            temps = []
            for state in states:
                attrs = state.get("attributes", {})
                if attrs.get("device_class") != "temperature":
                    continue
                friendly = attrs.get("friendly_name", state["entity_id"])
                if name and _norm(name) not in _norm(friendly):
                    continue
                temps.append(f"{friendly} : {state['state']} degrés")
            if not temps:
                return "Je ne trouve pas de capteur de température correspondant."
            return ". ".join(temps[:8]) + "."

        domains = ["light", "switch", "scene", "script", "fan"]
        target = _find(states, name, domains)
        if target is None:
            return f"Je ne trouve pas d'appareil nommé {name} dans Home Assistant."
        entity = target["entity_id"]
        domain = entity.split(".")[0]
        friendly = target.get("attributes", {}).get("friendly_name", entity)
        service = {"on": "turn_on", "off": "turn_off", "toggle": "toggle"}.get(action)
        if service is None:
            return "Action inconnue, dites allumer, éteindre ou basculer."
        if domain in ("scene", "script"):
            service = "turn_on"
        _api(f"/api/services/{domain}/{service}", {"entity_id": entity})
        verb = {"turn_on": "allumé", "turn_off": "éteint", "toggle": "basculé"}[service]
        return f"C'est fait, {friendly} est {verb}."
    except Exception as exc:
        return f"Home Assistant n'a pas répondu : {exc}"
