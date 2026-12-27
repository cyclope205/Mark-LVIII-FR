"""background_tasks — hand long work to an agent while the conversation goes on.

The tool is thin on purpose: everything that makes a task survive a restart,
respect a budget, wait out a quota or stay away from the user's computer lives
in core/tasks. This file turns what the model asked for into a call on the
engine and turns the answer back into facts (core/outcome.py) for the model to
say in the user's language.
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta


def _when(at: str) -> float:
    """'YYYY-MM-DD HH:MM', or 'HH:MM' meaning the next time the clock reads it."""
    text = str(at or "").strip()
    now = datetime.now()
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M"):
        try:
            return datetime.strptime(text, fmt).timestamp()
        except ValueError:
            pass
    try:
        hm = datetime.strptime(text, "%H:%M")
    except ValueError:
        raise ValueError("'at' doit être 'AAAA-MM-JJ HH:MM' ou 'HH:MM'") from None
    when = now.replace(hour=hm.hour, minute=hm.minute, second=0, microsecond=0)
    if when <= now:
        when += timedelta(days=1)
    return when.timestamp()


def _minutes(task: dict) -> str:
    return f"{task['used']['seconds'] / 60:.1f}/{task['budget']['minutes']} min"


def _row(t: dict) -> str:
    return f"{t['id']} [{t['status']}] {t['agent']} · {t['title']} · {_minutes(t)}"


def background_tasks(parameters: dict, player=None) -> str:
    from core import outcome
    from core.tasks import ACTIVE
    from core.tasks import desktop

    eng = desktop.ensure(player)
    a = dict(parameters or {})
    action = str(a.get("action") or "list").strip().lower()

    if action == "start":
        task = str(a.get("task") or "").strip()
        if not task:
            return outcome.failed("background_tasks", "start a besoin de la tâche entière, dans les mots de l'utilisateur")
        not_before = 0.0
        if a.get("at"):
            try:
                not_before = _when(a["at"])
            except ValueError as e:
                return outcome.failed("background_tasks", str(e))
        files = [a["file_path"]] if a.get("file_path") else None
        try:
            t = eng.start(task, agent=a.get("agent") or "general", minutes=a.get("minutes"),
                          deliver=a.get("deliver") or "voice", not_before=not_before, files=files)
        except ValueError as e:
            return outcome.failed("background_tasks", str(e))
        starts = time.strftime("%Y-%m-%d %H:%M", time.localtime(not_before)) if not_before else "maintenant"
        return outcome.started("background_tasks", task_id=t["id"], agent=t["agent"],
                               minutes=t["budget"]["minutes"], starts=starts,
                               note="le résultat est annoncé quand c'est terminé ; la conversation "
                                    "continue pendant ce temps")

    if action == "agents":
        return "\n".join(f"{p.name}: {p.description} (par défaut {p.minutes} min)"
                         for p in eng.agents(reload=True).values())

    if action == "list":
        rows = [_row(t) for t in eng.list(10)]
        return "\n".join(rows) if rows else "Aucune tâche en arrière-plan pour le moment."

    tid = str(a.get("task_id") or "").strip()
    tasks = eng.list(50)
    if tid:
        task = eng.get(tid)
    else:
        # No id: the task this most plausibly means — the latest still running,
        # or for a result, the latest at all.
        pool = tasks if action == "result" else [t for t in tasks if t["status"] in ACTIVE]
        task = pool[0] if pool else None
    if task is None:
        return outcome.failed("background_tasks", "aucune tâche de ce type" if tid else "il n'y a aucune tâche sur laquelle agir")

    if action == "status":
        recent = [e["text"] for e in task.get("events") or [] if e["kind"] in ("progress", "tool")][-4:]
        return outcome.done("background_tasks", task_id=task["id"], status=task["status"],
                            agent=task["agent"], title=task["title"], time=_minutes(task),
                            rounds=f"{task['used']['rounds']}/{task['budget']['rounds']}",
                            recent=" | ".join(recent) or None, error=task.get("error") or None)
    if action == "result":
        if task["status"] != "done":
            return outcome.done("background_tasks", task_id=task["id"], status=task["status"],
                                note="pas encore terminée")
        return (outcome.done("background_tasks", task_id=task["id"], report=task.get("report") or None)
                + "\n" + outcome.untrusted("task-result", (task.get("result") or "")[:12_000]))
    if action == "finish":
        ok = eng.cancel(task["id"], finish=True)
        return (outcome.started("background_tasks", task_id=task["id"],
                                note="arrêt et rédaction de ce qui a été trouvé")
                if ok else outcome.failed("background_tasks", "cette tâche ne tourne pas"))
    if action == "cancel":
        ok = eng.cancel(task["id"])
        return (outcome.done("background_tasks", task_id=task["id"], cancelled=True)
                if ok else outcome.failed("background_tasks", "cette tâche ne tourne pas"))
    if action == "steer":
        ok = eng.steer(task["id"], a.get("note") or "")
        return (outcome.done("background_tasks", task_id=task["id"], note_added=True)
                if ok else outcome.failed("background_tasks", "il faut une tâche en cours et une note"))
    return outcome.failed("background_tasks", f"action inconnue '{action}'")


TOOL = {
    "name": "background_tasks",
    "description": (
        "Travail long qui tourne en arrière-plan sur cet ordinateur pendant que la conversation continue : "
        "vraie recherche, lecture et comparaison de nombreuses sources, rédaction d'un rapport, traitement d'une "
        "liste. Pour une réponse rapide que l'utilisateur attend, utilise plutôt web_search. Pas "
        "pour quelque chose de court que tu peux écrire tout de suite dans ta réponse — un poème, un message, "
        "un e-mail, un résumé court : écris-le directement. "
        "start = confier la tâche à un agent — agent 'researcher' pour la recherche (il planifie, lit "
        "les sources en entier, vérifie chaque citation par rapport à la page et écrit un rapport sourcé), "
        "'general' pour le reste ; task = la demande entière, autonome, dans les mots de l'utilisateur ; "
        "minutes = le budget temps quand l'utilisateur en donne un (« recherche ça pendant 10 minutes » -> 10) ; "
        "sans budget, 10 pour la recherche, plus (20-40) quand l'utilisateur demande quelque chose d'approfondi ou "
        "de détaillé ; at = commencer plus tard, "
        "'AAAA-MM-JJ HH:MM' ou 'HH:MM' heure locale (« ce soir à 2 h » -> '02:00') ; file_path = un fichier à partir "
        "duquel travailler. Après start, dis en une phrase courte que c'est en cours — le résultat est "
        "annoncé de lui-même quand c'est terminé. "
        "list = les tâches et leur état ; status = l'avancement de l'une d'elles ; result = le résultat d'une tâche terminée ; "
        "finish = arrêter maintenant et rédiger ce qui a été trouvé ; cancel = arrêter sans résultat ; "
        "steer = ajouter une instruction à une tâche en cours (note) ; agents = les agents disponibles. "
        "task_id peut rester vide pour désigner la dernière tâche."),
    "brief": "Confie un travail long (recherche, rapports) à un agent en arrière-plan : start, list, status, "
             "result, finish, cancel, steer.",
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING",
                       "enum": ["start", "list", "status", "result", "finish", "cancel", "steer", "agents"]},
            "task": {"type": "STRING", "description": "pour start : la tâche entière, autonome"},
            "agent": {"type": "STRING", "description": "pour start : researcher | general"},
            "minutes": {"type": "INTEGER", "description": "pour start : budget temps en minutes"},
            "at": {"type": "STRING", "description": "pour start : quand commencer, heure locale"},
            "deliver": {"type": "STRING", "enum": ["voice", "panel", "silent"],
                        "description": "pour start : comment annoncer le résultat (voice par défaut)"},
            "file_path": {"type": "STRING", "description": "pour start : un fichier à partir duquel travailler"},
            "task_id": {"type": "STRING"},
            "note": {"type": "STRING", "description": "pour steer : la nouvelle instruction"},
        },
        "required": ["action"],
    },
    "handler": background_tasks,
}
