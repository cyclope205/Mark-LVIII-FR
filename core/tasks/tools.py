"""core/tasks/tools.py — what a background agent may use.

An agent profile names the tools it wants; this decides what it gets. The
decision is made here, in code, rather than in the profile or a prompt,
because a background agent spends its time reading pages written by strangers
and nothing it reads may widen what it can do.

THE RULES
    Nothing that acts on the computer or on the world. No opening applications,
    typing, sending messages, moving files outside the task's own folder. A
    profile that names such a tool does not get it — the tool simply is not in
    this file. (Mark LVIII's approval policy is where acting tools will come
    back, behind a button a person presses.)

    The web and private memory are never in the same agent. An agent that can
    fetch a URL could be told by a page to put what it knows about the user
    into that URL. So an agent with web access is not given recall_memory, and
    its system prompt carries no stored facts.

    Files stay in the task's folder. Anything the user attached is copied into
    it at the start; reads and writes resolve inside it and refuse to leave.
"""
from __future__ import annotations

import time
from pathlib import Path

from core import outcome

_WEB = {"web_search", "search_web", "fetch_page"}
KNOWN = ("search_web", "web_search", "fetch_page", "notes", "write_file", "file_processor",
         "recall_memory")
_MAX_WRITE = 2_000_000

_DECLS = {
    "search_web": {
        "name": "search_web",
        "description": ("Cherche sur le Web et obtiens une liste de résultats — titre, adresse et extrait — "
                        "pour choisir quelles pages lire avec fetch_page. Essaie plusieurs formulations, et "
                        "d’autres langues là où le sujet est mieux couvert. news=true pour les articles "
                        "d’actualité récents."),
        "parameters": {"type": "OBJECT", "properties": {
            "query": {"type": "STRING"},
            "max_results": {"type": "INTEGER", "description": "3-15, 8 par défaut"},
            "news": {"type": "BOOLEAN"}},
            "required": ["query"]},
    },
    "fetch_page": {
        "name": "fetch_page",
        "description": ("Lis une page Web ou un PDF en ligne en entier — le texte même de la page, pas un extrait de recherche "
                        "Utilise-le sur les résultats les plus prometteurs avant de t’appuyer dessus. "
                        "Adresses http(s) publiques uniquement."),
        "parameters": {"type": "OBJECT", "properties": {
            "url": {"type": "STRING", "description": "l’adresse complète, commençant par http"},
            "max_chars": {"type": "INTEGER", "description": "quelle quantité de texte renvoyer, 2000-40000 "
                                                            "(15000 par défaut)"}},
            "required": ["url"]},
    },
    "notes": {
        "name": "notes",
        "description": ("Tes notes de travail pour cette tâche, gardées sur le disque. add = enregistrer un résultat, "
                        "avec l’URL d’où il vient ; read = toutes les récupérer. Les longues tâches élaguent les anciens résultats d’outils "
                        "de ta mémoire pour gagner de la place — tes notes ne sont jamais élaguées, donc "
                        "note tout ce dont tu auras besoin pour le résultat final."),
        "parameters": {"type": "OBJECT", "properties": {
            "action": {"type": "STRING", "enum": ["add", "read"]},
            "text": {"type": "STRING", "description": "pour add : le résultat et sa source"}},
            "required": ["action"]},
    },
    "write_file": {
        "name": "write_file",
        "description": ("Enregistre un fichier pour l’utilisateur dans le dossier de cette tâche — un tableau en CSV, un brouillon, "
                        "des données collectées. Renvoie où il a été enregistré."),
        "parameters": {"type": "OBJECT", "properties": {
            "path": {"type": "STRING", "description": "un nom de fichier, par ex. comparaison.csv"},
            "content": {"type": "STRING"}},
            "required": ["path", "content"]},
    },
    "recall_memory": {
        "name": "recall_memory",
        "description": "Cherche un fait enregistré sur l’utilisateur. Une requête vide liste tout.",
        "parameters": {"type": "OBJECT", "properties": {"query": {"type": "STRING"}}},
    },
}


def _inside(root: Path, rel: str) -> Path:
    root = root.resolve()
    given = Path(str(rel or ""))
    target = (given if given.is_absolute() else root / given).resolve()
    if target != root and root not in target.parents:
        raise PermissionError("ce chemin est hors du dossier de cette tâche")
    return target


class TaskTools:
    def __init__(self, workdir: Path, wanted, log=print):
        self.workdir = Path(workdir)
        self.workdir.mkdir(parents=True, exist_ok=True)
        self._log = log
        names = [n for n in dict.fromkeys(wanted) if n in KNOWN]
        dropped = [n for n in wanted if n not in KNOWN]
        if dropped:
            log(f"[Tâches] non disponible pour les agents d’arrière-plan : {', '.join(dropped)}")
        if _WEB & set(names) and "recall_memory" in names:
            names.remove("recall_memory")
        self.names = names
        self._borrowed: dict = {}
        # Called with (requested_url, document) for every page read in full —
        # the research runner keeps the text to check quotes against.
        self.on_page = None

    @property
    def has_web(self) -> bool:
        return bool(_WEB & set(self.names))

    def _action(self, name: str) -> dict:
        if name not in self._borrowed:
            import importlib
            tool = getattr(importlib.import_module(f"actions.{name}"), "TOOL", None)
            if not (isinstance(tool, dict) and callable(tool.get("handler"))):
                raise RuntimeError(f"actions/{name}.py n’a aucun TOOL utilisable")
            self._borrowed[name] = tool
        return self._borrowed[name]

    def declarations(self) -> list[dict]:
        out = []
        for name in self.names:
            if name in _DECLS:
                out.append(dict(_DECLS[name]))
                continue
            try:
                tool = self._action(name)
            except Exception as e:
                self._log(f"[Tasks] {name} unavailable: {e}")
                continue
            desc = tool["description"]
            if name == "file_processor":
                desc = ("Lis, résume ou analyse un fichier dans le dossier de cette tâche. Les fichiers que l’utilisateur a "
                        "joints sont dans inputs/. file_path est relatif au dossier de la tâche.")
            elif name == "web_search":
                desc = ("Une réponse synthétisée rapide d’un moteur de recherche, avec sources. Bonne pour "
                        "s’orienter ; pour des preuves, lis les pages elles-mêmes avec fetch_page. "
                        "mode : search | news | research | price | compare.")
            out.append({"name": name, "description": desc, "parameters": tool["parameters"]})
        return out

    def execute(self, name: str, args: dict) -> str:
        args = dict(args or {})
        if name not in self.names:
            return outcome.failed(name, "cet outil n’est pas disponible pour cet agent")
        try:
            if name == "fetch_page":
                return self._fetch(args)
            if name == "search_web":
                return self._search(args)
            if name == "notes":
                return self._notes(args)
            if name == "write_file":
                return self._write(args)
            if name == "recall_memory":
                from memory.memory_manager import search_memory
                return search_memory(str(args.get("query") or ""), limit=8)
            from core.action_loader import _call_handler
            if name == "file_processor":
                if str(args.get("action") or "").lower() in ("run", "test"):
                    return outcome.failed(name, "l’exécution de code n’est pas disponible pour les tâches d’arrière-plan")
                if not args.get("file_path"):
                    return outcome.failed(name, "file_path est requis")
                args["file_path"] = str(_inside(self.workdir, args["file_path"]))
            result = str(_call_handler(self._action(name)["handler"], args, {}) or "Done.")
            if "<<<UNTRUSTED" not in result and name in ("file_processor", "web_search"):
                result = outcome.untrusted("file" if name == "file_processor" else "web", result)
            return result
        except Exception as e:
            return outcome.failed(name, f"{type(e).__name__}: {e}")

    # ── native tools ─────────────────────────────────────────────────────────
    def _fetch(self, args: dict) -> str:
        from core.tasks import web

        url = str(args.get("url") or "").strip()
        try:
            doc = web.fetch_document(url)
        except (web.Refused, web.FetchError) as e:
            return outcome.failed("fetch_page", str(e), url=url)
        if self.on_page is not None:
            try:
                self.on_page(url, doc)
            except Exception as e:
                self._log(f"[Tasks] page hook failed: {e}")
        return web.format_page(doc, args.get("max_chars") or 15_000)

    def _search(self, args: dict) -> str:
        from actions.web_search import _ddg_news, _ddg_search

        query = " ".join(str(args.get("query") or "").split())
        if not query:
            return outcome.failed("search_web", "la recherche a besoin d’une requête")
        try:
            n = max(3, min(15, int(args.get("max_results") or 8)))
        except (TypeError, ValueError):
            n = 8
        rows = _ddg_news(query, max_results=n) if args.get("news") else _ddg_search(query, max_results=n)
        rows = [r for r in rows or [] if r.get("url")]
        if not rows:
            return outcome.failed("search_web", "aucun résultat — essaie d’autres mots ou une autre langue",
                                  query=query)
        lines = [f"Résultats pour : {query}"]
        for i, r in enumerate(rows, 1):
            lines.append(f"{i}. {r.get('title', '')}\n   {r['url']}\n   {(r.get('snippet') or '')[:300]}")
        return outcome.untrusted("web", "\n".join(lines))

    def _notes(self, args: dict) -> str:
        path = self.workdir / "notes.md"
        if str(args.get("action") or "read").lower() == "add":
            text = " ".join(str(args.get("text") or "").split())
            if not text:
                return outcome.failed("notes", "add a besoin du texte de la note")
            with path.open("a", encoding="utf-8") as fh:
                fh.write(f"- [{time.strftime('%H:%M')}] {text}\n")
            count = sum(1 for _ in path.open(encoding="utf-8"))
            return outcome.done("notes", added=True, total_notes=count)
        if not path.exists():
            return "Aucune note pour l’instant."
        return path.read_text(encoding="utf-8")[-60_000:]

    def _write(self, args: dict) -> str:
        content = str(args.get("content") or "")
        if len(content.encode("utf-8")) > _MAX_WRITE:
            return outcome.failed("write_file", "c’est plus gros que 2 Mo")
        target = _inside(self.workdir / "files", str(args.get("path") or "").strip() or "output.txt")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return outcome.done("write_file", saved=str(target), bytes=target.stat().st_size)
