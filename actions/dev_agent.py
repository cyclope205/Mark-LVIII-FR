import subprocess
import sys
import hashlib
import json
import re
import shutil
import threading
import time
from pathlib import Path


def get_base_dir():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


BASE_DIR         = get_base_dir()
API_CONFIG_PATH  = BASE_DIR / "config" / "api_keys.json"
PROJECTS_DIR     = Path.home() / "Desktop" / "JarvisProjects"
MAX_FIX_ATTEMPTS = 5
# Model choice, timeout and fallback ladder all live in core/gemini.py.
from core import gemini

MODEL_PLANNER    = gemini.SMART
MODEL_WRITER     = gemini.SMART

def _get_api_key() -> str:
    with open(API_CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)["gemini_api_key"]


def _coding_provider() -> str:
    """The service chosen under ENGINE & PROVIDERS → CODING, or ''."""
    try:
        from memory.config_manager import get_coding_provider
        return get_coding_provider()
    except Exception:
        return ""


def _get_model(model_name: str = gemini.SMART):
    """Planning and writing whole files — the reasoning tier, and a long
    deadline because the answer is a source file rather than a sentence.

    A coding model chosen in the panel is tried first, with the Gemini ladder
    behind it. Its deadline is longer still: a reasoning model thinks before
    it writes, and a whole file from one routinely takes past a minute."""
    provider = _coding_provider()

    class _W:
        def generate_content(self, contents):
            resp = gemini.call(contents, tier=model_name,
                               timeout_ms=180000 if provider else 60000,
                               provider=provider)
            if resp is None:
                raise RuntimeError("tous les modèles de l'échelle ont échoué")
            return resp

    return _W()


def _strip_fences(text: str) -> str:
    # A reasoning model's thinking, when a server passes it through inline.
    # Saved to disk it is a syntax error on line one of every file.
    text = re.sub(r"(?is)<think(?:ing)?>.*?</think(?:ing)?>", "", text or "")
    text = text.strip()
    text = re.sub(r"^```[a-zA-Z]*\r?\n?", "", text)
    text = re.sub(r"\r?\n?```\s*$", "", text)
    return text.strip()


def _is_rate_limit(error: Exception) -> bool:
    msg = str(error).lower()
    return "429" in msg or "quota" in msg or "resource_exhausted" in msg


def _parse_traceback(output: str, project_files: list[str]) -> tuple[str | None, int | None]:

    pattern = re.compile(r'File ["\']([^"\']+\.py)["\'],\s+line\s+(\d+)', re.IGNORECASE)
    matches = pattern.findall(output)

    for raw_path, line_str in reversed(matches):
        raw_name = Path(raw_path).name
        for pf in project_files:
            if Path(pf).name == raw_name or pf == raw_path or raw_path.endswith(pf):
                return pf, int(line_str)

    return None, None


def _classify_error(output: str) -> str:

    low = output.lower()

    if any(x in low for x in ("no module named", "modulenotfounderror", "importerror")):
        return "dependency_error"

    if "syntaxerror" in low or "invalid syntax" in low:
        return "syntax_error"
    
    if "cannot import" in low or "importerror" in low:
        return "import_error"

    if any(x in low for x in (
        "traceback", "exception", "error:", "nameerror", "typeerror",
        "attributeerror", "valueerror", "keyerror", "indexerror",
        "zerodivisionerror", "filenotfounderror", "permissionerror",
    )):
        return "runtime_error"

    return "none"


def _has_error(output: str, run_command: str) -> bool:
    
    low = output.lower()

    if "timed out" in low or "délai dépassé" in low:
        return False

    if not output.strip():
        return False

    error_type = _classify_error(output)
    return error_type != "none"

class RateLimitError(Exception):
    pass


def _plan_project(description: str, language: str) -> dict:
    model = _get_model(MODEL_PLANNER)

    prompt = f"""Tu es un architecte logiciel senior. Crée un plan de fichiers minimal et complet pour ce projet.

Langage : {language}
Description : {description}

Renvoie UNIQUEMENT du JSON valide — pas de markdown, pas d'explication :
{{
  "project_name": "snake_case_name",
  "entry_point": "main.py",
  "files": [
    {{
      "path": "main.py",
      "description": "Point d'entrée — ce qu'il fait et quels modules il importe",
      "imports": ["utils.helpers", "core.engine"]
    }},
    {{
      "path": "utils/helpers.py",
      "description": "Utilitaires d'aide — quelles fonctions il expose",
      "imports": []
    }}
  ],
  "run_command": "python main.py",
  "dependencies": ["requests"]
}}

Règles critiques :
1. Liste les fichiers en ORDRE DE DÉPENDANCE — les fichiers sans imports d'abord, le point d'entrée en dernier.
2. Le champ "imports" doit lister tout autre module du projet que ce fichier importe (notation pointée, ex. "utils.helpers").
3. Reste minimal — uniquement les fichiers vraiment nécessaires.
4. Le point d'entrée doit être dans la liste des fichiers.
5. Utilise uniquement des chemins relatifs (ex. "utils/helpers.py", pas de chemins absolus).
6. Les modules de la bibliothèque standard (os, sys, json, etc.) ne vont PAS dans "dependencies".

JSON:"""

    try:
        response = model.generate_content(prompt)
        raw = _strip_fences(response.text)
        return json.loads(raw)
    except json.JSONDecodeError as e:
        raise ValueError(f"Le planificateur a renvoyé un JSON invalide : {e}\nRaw: {response.text[:300]}")
    except Exception as e:
        if _is_rate_limit(e):
            raise RateLimitError(str(e))
        raise

def _write_file(
    file_info: dict,
    project_description: str,
    all_files: list[dict],
    language: str,
    project_dir: Path,
    already_written: dict[str, str],
) -> str:
    model = _get_model(MODEL_WRITER)

    file_path = file_info["path"]
    file_desc = file_info.get("description", "")
    file_imports = file_info.get("imports", [])

    file_list = "\n".join(
        f"  [{i+1}] {f['path']}: {f.get('description', '')}"
        for i, f in enumerate(all_files)
    )

    dependency_context = ""
    for dep_dotted in file_imports:
        dep_path = dep_dotted.replace(".", "/") + ".py"
        if dep_path in already_written:
            code_snippet = already_written[dep_path][:2000]
            dependency_context += f"\n\n--- {dep_path} (tu dois importer depuis ceci) ---\n{code_snippet}"

    lang_rules = ""
    if language.lower() == "python":
        lang_rules = """
Règles spécifiques à Python :
- Utilise des annotations de type pour toutes les signatures de fonctions.
- Ajoute des docstrings (en français) pour toutes les fonctions et classes publiques.
- Utilise la garde if __name__ == "__main__": dans le point d'entrée.
- Pour les imports relatifs dans le projet, utilise : from utils.helpers import foo  (correspond exactement à la structure du projet).
- N'utilise PAS d'imports relatifs implicites (from . import ...) sauf si c'est un vrai package avec __init__.py.
- Si c'est un sous-dossier de package, crée les fichiers __init__.py là où il faut."""
    elif language.lower() in ("javascript", "typescript", "js", "ts"):
        lang_rules = """
Règles spécifiques JS/TS :
- Utilise les modules ES (import/export), pas CommonJS (require).
- Ajoute des commentaires JSDoc (en français) pour toutes les fonctions exportées.
- Gère les rejets de promesses avec try/catch dans les fonctions async."""

    prompt = f"""Tu es un développeur {language} senior écrivant du code de qualité production pour un vrai projet. Commentaires et textes destinés à l'utilisateur en français.

Objectif du projet : {project_description}

Structure complète des fichiers du projet (en ordre de dépendance) :
{file_list}

{f"Dépendances que ce fichier doit importer depuis d'autres fichiers du projet :{dependency_context}" if dependency_context else ""}

Ta tâche : écrire le code complet et fonctionnel pour : {file_path}
But de ce fichier : {file_desc}
{f"Ce fichier importe depuis : {', '.join(file_imports)}" if file_imports else "Ce fichier n'a aucun import interne au projet."}

{lang_rules}

Règles générales :
- Renvoie UNIQUEMENT du code brut. Absolument aucune explication, pas de markdown, pas de triples backticks.
- Écris du code COMPLET et EXÉCUTABLE — pas de placeholders, pas de "# TODO", pas de stubs "pass".
- Chaque import doit venir de la bibliothèque standard, des dépendances listées, ou des fichiers du projet montrés ci-dessus.
- Fais correspondre les chemins d'import EXACTEMENT aux chemins de fichiers de la structure du projet (ex. si le fichier est "utils/helpers.py", importe avec "from utils.helpers import ...").
- Utilise une gestion d'erreurs correcte (try/except) là où il y a des E/S ou des appels réseau.
- Le code doit fonctionner correctement quand le point d'entrée du projet est lancé depuis le dossier racine du projet.

Code pour {file_path} :"""

    try:
        response = model.generate_content(prompt)
        code = _strip_fences(response.text)

        full_path = project_dir / file_path
        full_path.parent.mkdir(parents=True, exist_ok=True)
        full_path.write_text(code, encoding="utf-8")

        print(f"[DevAgent] ✅ Written: {file_path} ({len(code)} chars)")
        return code

    except Exception as e:
        if _is_rate_limit(e):
            raise RateLimitError(str(e))
        raise

def _install_dependencies(dependencies: list[str], project_dir: Path) -> str:
    if not dependencies:
        return "Aucune dépendance externe."

    to_install = []
    for dep in dependencies:
        pkg_name = re.split(r"[>=<!]", dep)[0].strip()
        result = subprocess.run(
            [sys.executable, "-m", "pip", "show", pkg_name],
            capture_output=True, text=True
        )
        if result.returncode != 0:
            to_install.append(dep)
        else:
            print(f"[DevAgent] ✓ Already installed: {pkg_name}")

    if not to_install:
        return f"Toutes les dépendances déjà installées : {', '.join(dependencies)}"

    print(f"[DevAgent] 📦 Installing: {to_install}")
    try:
        result = subprocess.run(
            [sys.executable, "-m", "pip", "install"] + to_install,
            capture_output=True, text=True,
            encoding="utf-8", errors="replace",
            timeout=120, cwd=str(project_dir)
        )
        if result.returncode == 0:
            return f"Installé : {', '.join(to_install)}"
        return f"Avertissement d'installation (non fatal) : {result.stderr[:200]}"
    except subprocess.TimeoutExpired:
        return "Délai dépassé pour l'installation des dépendances (non fatal)."
    except Exception as e:
        return f"Erreur d'installation (non fatale) : {e}"

def _open_vscode(project_dir: Path) -> bool:
    vscode_candidates = [
        "code",
        rf"C:\Users\{Path.home().name}\AppData\Local\Programs\Microsoft VS Code\bin\code.cmd",
        r"C:\Program Files\Microsoft VS Code\bin\code.cmd",
    ]
    for cmd in vscode_candidates:
        try:
            subprocess.Popen(
                [cmd, str(project_dir)],
                shell=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL
            )
            time.sleep(1.5)
            print(f"[DevAgent] 💻 VSCode opened: {project_dir}")
            return True
        except Exception:
            continue
    return False

def _run_project(run_command: str, project_dir: Path, timeout: int = 30) -> str:
    print(f"[DevAgent] 🚀 Running: {run_command}")
    try:
        parts = run_command.split()
        if parts[0].lower() == "python":
            parts[0] = sys.executable

        result = subprocess.run(
            parts,
            capture_output=True, text=True,
            encoding="utf-8", errors="replace",
            timeout=timeout,
            cwd=str(project_dir)
        )

        stdout = result.stdout.strip()
        stderr = result.stderr.strip()

        combined_parts = []
        if stdout:
            combined_parts.append(f"STDOUT:\n{stdout}")
        if stderr:
            combined_parts.append(f"STDERR:\n{stderr}")

        return "\n\n".join(combined_parts) if combined_parts else "Exécuté sans aucune sortie."

    except subprocess.TimeoutExpired:
        return f"Délai dépassé après {timeout} s — une application longue (serveur/GUI) fonctionne probablement."
    except FileNotFoundError as e:
        return f"Commande introuvable : {e}"
    except Exception as e:
        return f"Erreur d'exécution : {e}"

def _try_auto_install(error_output: str, project_dir: Path) -> bool:
    """If there is a ModuleNotFoundError, tries to auto-install the missing package."""
    pattern = re.compile(
        r"No module named ['\"]([a-zA-Z0-9_\-\.]+)['\"]", re.IGNORECASE
    )
    match = pattern.search(error_output)
    if not match:
        return False

    pkg = match.group(1).replace("_", "-").split(".")[0]
    print(f"[DevAgent] 🔧 Auto-installing missing package: {pkg}")
    try:
        result = subprocess.run(
            [sys.executable, "-m", "pip", "install", pkg],
            capture_output=True, text=True,
            encoding="utf-8", errors="replace",
            timeout=60, cwd=str(project_dir)
        )
        return result.returncode == 0
    except Exception:
        return False

def _fix_files(
    error_output: str,
    project_description: str,
    all_files: list[dict],
    file_codes: dict[str, str],
    language: str,
    project_dir: Path,
    entry_point: str,
) -> dict[str, str]:

    model = _get_model(MODEL_PLANNER)

    error_file, error_line = _parse_traceback(error_output, list(file_codes.keys()))
    error_type = _classify_error(error_output)

    files_to_fix: list[str] = []

    if error_file:
        files_to_fix.append(error_file)
        if error_type == "import_error":
            for fi in all_files:
                if error_file.replace("/", ".").replace(".py", "") in fi.get("imports", []):
                    p = fi["path"]
                    if p not in files_to_fix:
                        files_to_fix.append(p)
    else:
        files_to_fix.append(entry_point)

    updated_codes: dict[str, str] = {}

    for fix_path in files_to_fix:
        current_code = file_codes.get(fix_path, "")

        other_ctx = ""
        for fp, code in file_codes.items():
            if fp != fix_path and code:
                snippet = code[:1500] + ("..." if len(code) > 1500 else "")
                other_ctx += f"\n--- {fp} ---\n{snippet}\n"

        line_hint = f"\nL'erreur semble être près de la ligne {error_line} dans ce fichier." if (
            error_line and fix_path == error_file
        ) else ""

        prompt = f"""Tu es un débogueur {language} expert. Corrige le fichier cassé ci-dessous.

Objectif du projet : {project_description}

Tous les fichiers du projet :
{chr(10).join(f"  - {f['path']}: {f.get('description', '')}" for f in all_files)}

Autres fichiers pour le contexte (lecture seule — corrige uniquement le fichier cible) :
{other_ctx[:3500]}

Fichier à corriger : {fix_path}{line_hint}
Type d'erreur : {error_type}

Sortie d'erreur :
{error_output[:2500]}

Code actuel (cassé) :
{current_code}

Rules:
- Renvoie UNIQUEMENT le code corrigé complet. Pas d'explication, pas de markdown, pas de backticks.
- Corrige TOUTES les erreurs visibles dans la sortie d'erreur.
- Garde toute la logique correcte existante — ne retire pas de fonctionnalités qui marchent.
- Assure-toi que les chemins d'import correspondent exactement à la structure réelle des fichiers du projet.
- N'introduis PAS de nouveaux bugs et ne retire pas la gestion d'erreurs.

Code corrigé pour {fix_path} :"""

        try:
            response = model.generate_content(prompt)
            fixed = _strip_fences(response.text)

            full_path = project_dir / fix_path
            full_path.parent.mkdir(parents=True, exist_ok=True)
            full_path.write_text(fixed, encoding="utf-8")

            updated_codes[fix_path] = fixed
            print(f"[DevAgent] 🔧 Fixed: {fix_path}")

        except Exception as e:
            if _is_rate_limit(e):
                raise RateLimitError(str(e))
            print(f"[DevAgent] ⚠️ Could not fix {fix_path}: {e}")

    return updated_codes

def _build_project(
    description: str,
    language: str,
    project_name: str,
    timeout: int,
    speak=None,
    player=None,
) -> str:

    def log(msg: str):
        _log(player, msg)

    provider = _coding_provider()
    log(f"Codage avec {provider.partition('@')[2] or provider}, Gemini en secours."
        if provider else "Codage avec les modèles de requêtes en arrière-plan.")
    _update("planning")
    log("Planification de la structure du projet...")
    try:
        plan = _plan_project(description, language)
    except RateLimitError:
        msg = "Limite de débit atteinte, monsieur. Réessaie dans un instant."
        if speak: speak(msg)
        return msg
    except ValueError as e:
        msg = f"La planification a échoué : {e}"
        if speak: speak(msg)
        return msg

    proj_name    = project_name or plan.get("project_name", "jarvis_project")
    proj_name    = re.sub(r"[^\w\-]", "_", proj_name)
    project_dir  = PROJECTS_DIR / proj_name
    project_dir.mkdir(parents=True, exist_ok=True)

    files        = plan.get("files", [])
    entry_point  = plan.get("entry_point", "main.py")
    run_command  = plan.get("run_command", f"python {entry_point}")
    dependencies = plan.get("dependencies", [])

    log(f"Projet : {proj_name} | Fichiers : {len(files)} | Entrée : {entry_point}")
    with _state_lock:
        if _JOB:
            _JOB["folder"] = proj_name
            _JOB["path"] = str(project_dir)
            _JOB["summary"] = (f"Nouveau projet {language} '{proj_name}' : "
                               f"{len(files)} fichiers, lancé avec `{run_command}`.")
            _JOB["files"] = {f.get("path", ""): {"action": "create", "state": "waiting",
                                                 "what": str(f.get("description", ""))}
                             for f in files if f.get("path")}
    _update("writing")

    def _dep_sort_key(fi: dict) -> int:
        return len(fi.get("imports", []))

    sorted_files = sorted(files, key=_dep_sort_key)

    file_codes: dict[str, str] = {}

    for file_info in sorted_files:
        file_path = file_info.get("path", "")
        if not file_path:
            continue

        _update(file=file_path, file_state="writing")
        log(f"Écriture de {file_path}...")
        for attempt in range(2):
            try:
                code = _write_file(
                    file_info=file_info,
                    project_description=description,
                    all_files=files,
                    language=language,
                    project_dir=project_dir,
                    already_written=file_codes,
                )
                file_codes[file_path] = code
                _update(file=file_path, file_state="done")
                time.sleep(0.4)
                break
            except RateLimitError:
                if attempt == 0:
                    log("Limite de débit — attente de 20 s...")
                    time.sleep(20)
                else:
                    _update(file=file_path, file_state="failed")
                    log(f"Nouvel essai après limite de débit échoué pour {file_path}, je passe.")
            except Exception as e:
                _update(file=file_path, file_state="failed")
                log(f"Échec d'écriture de {file_path} : {e}")
                break

    if not file_codes:
        msg = "Je n'ai pu écrire aucun fichier du projet, monsieur."
        if speak: speak(msg)
        return msg

    if dependencies:
        _update("installing")
        log(f"Installation de {', '.join(dependencies)}...")
        install_result = _install_dependencies(dependencies, project_dir)
        log(install_result)

    _open_vscode(project_dir)

    last_output   = ""
    auto_installs = 0  

    _update("testing")
    for attempt in range(1, MAX_FIX_ATTEMPTS + 1):
        log(f"Exécution du projet (tentative {attempt}/{MAX_FIX_ATTEMPTS})...")
        last_output = _run_project(run_command, project_dir, timeout)
        log(f"Aperçu de la sortie : {last_output[:150]}")

        if not _has_error(last_output, run_command):
            msg = (
                f"Le projet '{proj_name}' fonctionne, monsieur. "
                f"Construit en {attempt} tentative{'s' if attempt > 1 else ''}. "
                f"Enregistré dans : {project_dir}"
            )
            if speak: speak(msg)
            return f"{msg}\n\nSortie :\n{last_output}"

        if attempt == MAX_FIX_ATTEMPTS:
            break

        error_type = _classify_error(last_output)
        if error_type == "dependency_error" and auto_installs < 3:
            installed = _try_auto_install(last_output, project_dir)
            if installed:
                auto_installs += 1
                log("Dépendance manquante installée, nouvel essai...")
                time.sleep(1)
                continue

        log(f"Correction des erreurs (type : {error_type})...")
        try:
            updated = _fix_files(
                error_output=last_output,
                project_description=description,
                all_files=files,
                file_codes=file_codes,
                language=language,
                project_dir=project_dir,
                entry_point=entry_point,
            )
            file_codes.update(updated)
            for fixed in updated:
                _update(file=fixed, file_state="done")
                log(f"{fixed} corrigé")
            time.sleep(1)
        except RateLimitError:
            msg = "Limite de débit atteinte pendant la correction. Projet enregistré, vérifie-le manuellement dans VSCode."
            if speak: speak(msg)
            return msg
        except Exception as e:
            log(f"L'étape de correction a échoué : {e}")

    msg = (
        f"Je n'ai pas pu entièrement corriger '{proj_name}' après {MAX_FIX_ATTEMPTS} tentatives, monsieur. "
        f"Le projet est enregistré dans {project_dir} — ouvre-le dans VSCode et vérifie manuellement."
    )
    if speak: speak(msg)
    return f"{msg}\n\nDernière erreur :\n{last_output[:600]}"


# ─────────────────────────────────────────────────────────────────────────────
#  Improving a folder that already exists
# ─────────────────────────────────────────────────────────────────────────────
# Building from nothing is the easy half. What people actually have is a folder
# that half works, and what they want is "add a settings page to this" or "fix
# whatever is wrong with it" — said out loud, with the folder dropped into the
# upload box. This is that.
#
# WHAT IT WILL NOT DO
#   * Write outside the folder. Every path the model names is resolved and
#     checked against the folder before anything touches the disk.
#   * Delete anything. Removing a user's file on a model's say-so is the one
#     mistake that is not cheap to undo, so the plan cannot ask for it.
#   * Run the project. A folder somebody hands over may be a server, a GUI or a
#     script that sends email. What IS run, in a separate process: changed
#     modules are imported, and in a JARVIS project each changed plugin is
#     called the way the app calls it — unless its code can act on the world
#     (send, delete, launch), in which case it is only loaded and validated.
#     See core/code_checks.py.
#
# WHAT IT READS FIRST
#   The project's own rules (AGENTS.md, CLAUDE.md or CONTRIBUTING.md) and, for
#   JARVIS itself, the thread-safe `player` methods read out of ui.py. Without
#   them a model writes code that is valid and wrong for this app — widgets
#   built off the Qt thread, a separate window instead of the quiz board.
#
# WHAT MAKES IT SAFE TO SAY YES TO
#   Every file is copied to .jarvis_backup/<time>/ inside the folder before it
#   is changed, and the whole job is one entry on the shared undo stack: "undo"
#   puts every file back and removes the ones it created.

_SKIP_DIRS = {".git", ".hg", ".svn", "node_modules", "venv", ".venv", "env",
              "__pycache__", ".mypy_cache", ".pytest_cache", "dist", "build",
              ".idea", ".vscode", ".next", "target", ".jarvis_backup"}
_BACKUP_DIR     = ".jarvis_backup"
_MAX_FILE_CHARS = 120_000     # bigger than this is generated or data, not code
_CONTEXT_CHARS  = 350_000     # file text sent to plan; MiniMax M3.1 takes 512K tokens
_MAX_TREE       = 1500        # paths listed for the model
_MAX_CHANGES    = 12          # files one request may touch
_FIX_ROUNDS     = 2
_TEST_ROUNDS    = 2           # test → fix → test again

# One folder job at a time. Two at once would write the same files from two
# plans and leave a backup folder that restores neither.
_job_lock = threading.Lock()
_job_name = ""

# The current (or last) folder job, as the panel draws it and as the assistant
# reports it when asked "what is it doing?" or "what did it do?". Replaced as a
# whole when a job starts; mutated only by the job's own thread, and copied
# under `_state_lock` by anybody reading it.
_state_lock = threading.Lock()
_JOB: dict = {}
_player_ref = None


_PHASES = {"improve": ["reading", "planning", "writing", "checking", "testing"],
           "build": ["planning", "writing", "installing", "testing"]}


def _new_job(folder: Path, model: str, instruction: str, player,
             kind: str = "improve") -> None:
    global _JOB, _player_ref
    with _state_lock:
        _JOB = {"folder": folder.name, "path": str(folder), "model": model,
                "kind": kind, "phases": _PHASES[kind],
                "request": instruction, "status": "starting",
                "started": time.time(), "finished": None, "summary": "",
                "files": {}, "steps": [], "result": ""}
    _player_ref = player
    _publish()


def _job_snapshot() -> dict:
    with _state_lock:
        snap = json.loads(json.dumps(_JOB)) if _JOB else {}
    return snap


def _publish() -> None:
    """Hand the job's current state to the interface, if it can draw one."""
    show = getattr(_player_ref, "show_code_job", None)
    if show is None:
        return
    try:
        show(_job_snapshot())
    except Exception:
        pass


def _update(status: str | None = None, file: str | None = None,
            file_state: str | None = None, **fields) -> None:
    with _state_lock:
        if not _JOB:
            return
        if status:
            _JOB["status"] = status
        if file and file_state:
            _JOB["files"].setdefault(file, {})["state"] = file_state
        _JOB.update(fields)
    _publish()


def _log(player, msg: str) -> None:
    try:
        print(f"[DevAgent] {msg}")
    except UnicodeEncodeError:       # a console on a legacy code page
        pass
    with _state_lock:
        if _JOB and _JOB.get("finished") is None:
            _JOB["steps"].append([round(time.time() - _JOB["started"], 1), msg])
            del _JOB["steps"][:-60]
    _publish()
    if player:
        try:
            player.write_log(f"[DevAgent] {msg}")
        except Exception:
            pass


def _status_report() -> str:
    """What the coding agent is doing, or did — for the assistant to say."""
    j = _job_snapshot()
    if not j:
        return ("L'agent de code n'a pas travaillé sur un dossier dans cette session. "
                "Dis-le à l'utilisateur, en une phrase.")
    took = (j["finished"] or time.time()) - j["started"]
    files = "; ".join(f"{p} ({f.get('action', '?')}, {f.get('state', '?')}): "
                      f"{f.get('what', '')}" for p, f in j["files"].items())
    recent = " | ".join(m for _t, m in j["steps"][-6:])
    head = (f"Agent de code sur '{j['folder']}' avec {j['model']} — statut : "
            f"{j['status']}, {took:.0f} s jusqu'ici" if j["finished"] is None
            else f"Agent de code terminé sur '{j['folder']}' avec {j['model']} "
                 f"en {took:.0f} s — statut : {j['status']}")
    return (f"{head}. Demande : {j['request']}. Plan : {j['summary'] or 'pas encore fait'}. "
            f"Fichiers : {files or 'aucun pour le moment'}. Étapes récentes : {recent}. "
            f"{('Résultat : ' + j['result']) if j['result'] else ''} "
            f"Réponds à la question de l'utilisateur à partir de ceci en une à trois phrases, "
            f"dans sa langue ; ne lis pas les chemins ni ce texte à voix haute mot pour mot.")


def _resolve_folder(raw: str) -> Path | None:
    """A folder from the upload box, a full path, or a name on the Desktop."""
    raw = (raw or "").strip().strip('"')
    if not raw:
        return None
    for cand in (Path(raw).expanduser(), Path.home() / "Desktop" / raw,
                 Path.home() / raw):
        try:
            if cand.is_dir():
                return cand.resolve()
        except OSError:
            continue
    return None


def _refusal(folder: Path) -> str:
    """Why this folder must not be handed to a model to rewrite, or ''."""
    home = Path.home().resolve()
    if folder == home or folder.parent == folder:
        return "C'est tout ton dossier personnel ou un lecteur — choisis un dossier de projet dedans, monsieur."
    low = str(folder).lower().replace("\\", "/")
    for bad in ("/windows", "/program files", "/programdata", "/usr/", "/system/"):
        if bad in low + "/":
            return "C'est un dossier système, monsieur — je ne laisserai pas un modèle le réécrire."
    if folder in {(home / n).resolve() for n in ("Desktop", "Documents", "Downloads")}:
        return "C'est tout un dossier personnel, monsieur — choisis le dossier de projet dedans."
    return ""


def _read_text(path: Path) -> str | None:
    """The file as text, or None for anything binary, huge or unreadable."""
    try:
        if path.stat().st_size > _MAX_FILE_CHARS * 2:
            return None
        raw = path.read_bytes()
    except OSError:
        return None
    if b"\0" in raw[:8192]:
        return None
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return text if len(text) <= _MAX_FILE_CHARS else None


_OUTLINE_RE = re.compile(r"^(\s*)(class \w+.*|(?:async )?def \w+\(.*)$")


def _outline(path: Path) -> str | None:
    """Every class and function signature of a Python file too large to send.

    A file left out entirely is a file the model does not know exists. That is
    how a quiz plugin came to open a separate window of its own when the app's
    main window — 7,000 lines, so never shown — already had a quiz board with
    a `show_quiz()` built for exactly that. Signatures are a few percent of a
    file and enough to know what is there to call."""
    if path.suffix != ".py":
        return None
    try:
        if path.stat().st_size > 3_000_000:
            return None
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    out = []
    for i, line in enumerate(lines, 1):
        m = _OUTLINE_RE.match(line)
        if m and len(m.group(1)) <= 4:
            out.append(f"{i:>6}: {line.rstrip()[:160]}")
    return "\n".join(out) or None


def _scan(folder: Path) -> tuple[list[str], dict[str, str], dict[str, str]]:
    """(every path, text of every readable file, outline of every Python file
    too large to read in full), skipping dependencies and build output. Paths
    use forward slashes on every system — they go into a prompt and come back
    out of one, and the model writes them that way."""
    import os
    from core.code_checks import Protection
    protection = Protection(folder)
    tree: list[str] = []
    texts: dict[str, str] = {}
    outlines: dict[str, str] = {}
    for root, dirs, files in os.walk(folder):
        dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS)
        for name in sorted(files):
            full = Path(root) / name
            rel = full.relative_to(folder).as_posix()
            if protection.reason(rel):
                # Named so the model knows it exists; its contents never go
                # into a prompt — they may be somebody's keys.
                tree.append(f"{rel}   [PROTECTED : ne jamais lire, ne jamais changer]")
                continue
            tree.append(rel)
            text = _read_text(full)
            if text is not None:
                texts[rel] = text
            elif (outline := _outline(full)) is not None:
                outlines[rel] = outline
            if len(tree) >= 20_000:
                return tree, texts, outlines
    return tree, texts, outlines


def _context(tree: list[str], texts: dict[str, str], budget: int,
             outlines: dict[str, str] | None = None) -> str:
    """The folder as the model sees it: the full list of paths, then as many
    files as fit — smallest first, so a budget spent on one generated file does
    not crowd out the twenty that hold the actual logic."""
    shown = tree[:_MAX_TREE]
    out = ["FICHIERS DANS LE DOSSIER :"] + [f"  {p}" for p in shown]
    if len(tree) > len(shown):
        out.append(f"  … et {len(tree) - len(shown)} de plus")
    used, left_out = 0, []
    for rel in sorted(texts, key=lambda r: len(texts[r])):
        body = texts[rel]
        if used + len(body) > budget:
            left_out.append(rel)
            continue
        out.append(f"\n===== {rel} =====\n{body}")
        used += len(body)
    for rel, outline in (outlines or {}).items():
        if used + len(outline) > budget:
            left_out.append(rel)
            continue
        out.append(f"\n===== {rel} (PLAN SEULEMENT — trop gros à montrer ; ce sont "
                   f"ses classes et fonctions, avec numéros de ligne) =====\n{outline}")
        used += len(outline)
    if left_out:
        out.append("\n(Non montrés pour raison de longueur : " + ", ".join(left_out[:40]) + ")")
    return "\n".join(out)


def _json_object(text: str) -> dict:
    """The JSON object in a model's answer, tolerating prose around it —
    with the same decoder plugins get from gemini.parse_json."""
    value = gemini.parse_json(_strip_fences(text))
    if not isinstance(value, dict):
        raise ValueError(f"aucun objet JSON dans la réponse : {text[:160]!r}")
    return value


def _safe_rel(folder: Path, rel: str) -> str | None:
    """A model-supplied path, as a clean relative path inside the folder, or
    None if it points anywhere else."""
    rel = str(rel or "").strip().replace("\\", "/").lstrip("/")
    if not rel or rel.startswith("~") or ":" in rel:
        return None
    parts = Path(rel).parts
    if ".." in parts or any(p in _SKIP_DIRS for p in parts):
        return None
    try:
        (folder / rel).resolve().relative_to(folder)
    except (ValueError, OSError):
        return None
    return Path(rel).as_posix()


def _plan_changes(folder: Path, instruction: str, context: str) -> dict:
    prompt = f"""Tu es un ingénieur senior qui modifie un projet existant.

Dossier du projet : {folder.name}
Demande : {instruction}

{context}

Décide quels fichiers changer ou créer pour satisfaire la demande. Renvoie UNIQUEMENT du JSON :
{{
  "summary": "une ou deux phrases, dites à l'utilisateur en français, disant ce que tu vas faire",
  "changes": [
    {{"path": "relative/path.ext", "action": "edit", "what": "exactement quoi changer dans ce fichier"}},
    {{"path": "new/file.ext", "action": "create", "what": "ce que contient ce nouveau fichier"}}
  ]
}}

Rules:
- "action" vaut "edit" pour un fichier listé ci-dessus, "create" pour un nouveau. Ne supprime ni ne renomme jamais de fichiers.
- Les fichiers marqués PROTECTED (secrets, réglages locaux, données personnelles) ne doivent jamais être
  changés, et rien n'en a besoin : les réglages sont changés par le programme à
  l'exécution via son propre code de réglages, pas en modifiant ses fichiers de config.
- Les chemins sont relatifs au dossier du projet, avec des barres obliques.
- Ne change que ce que la demande nécessite — au plus {_MAX_CHANGES} fichiers.
- Garde le style, la structure et les bibliothèques existants du projet. Avant d'écrire
  quoi que ce soit de nouveau, cherche quelque chose que le projet a déjà pour ce travail — une
  fonction, un panneau ou un aide existant — et utilise-le.
- Chaque fichier est écrit séparément, les fichiers ne peuvent donc aller ensemble que si le
  plan dit comment. Ordonne "changes" pour qu'un fichier vienne AVANT chaque fichier qui
  l'importe, l'appelle ou le lance. Dans "what", nomme les fonctions exactes,
  arguments, options de ligne de commande et clés de données qu'un fichier fournit ou utilise, et utilise
  les mêmes noms dans chaque fichier qui s'y réfère.
- Si la demande est peu claire ou impossible, renvoie une liste "changes" vide et explique dans "summary" (en français).

JSON:"""
    resp = _get_model(MODEL_PLANNER).generate_content(prompt)
    return _json_object(resp.text)


_PLACEHOLDER = re.compile(
    r"(rest of (the )?(file|code)|remaining code|unchanged code|code unchanged|"
    r"same as before|existing code here|\.\.\. ?\(?unchanged|"
    r"reste du (fichier|code)|code inchangé|fichier inchangé|même chose qu'avant)", re.IGNORECASE)


def _rejected(rel: str, old: str, new: str) -> str:
    """Why a new version of a file must not be saved, or ''."""
    if _looks_truncated(old, new):
        return "le modèle a renvoyé un fichier incomplet"
    from core.code_checks import dropped_data
    lost = dropped_data(rel, old, new) if old else ""
    if lost:
        return f"la nouvelle version supprime silencieusement des réglages existants ({lost})"
    return ""


def _looks_truncated(old: str, new: str) -> bool:
    """A model that answers with "# rest of the file unchanged" has not written
    the file — saving it would delete everything that comment stands for."""
    if not new.strip():
        return True
    if _PLACEHOLDER.search(new) and not _PLACEHOLDER.search(old or ""):
        return True
    return bool(old) and len(old) > 2000 and len(new) < len(old) * 0.3


_WRITTEN_CHARS = 150_000    # code from earlier files of the same job, per prompt


def _written_block(written: dict[str, str], rel: str) -> str:
    """The files this job has already written, in full — the ones `rel` must
    agree with. The reason this exists: a plugin and the window it launched
    were written in separate calls, each seeing only a one-line description of
    the other, and the plugin passed command-line flags the window did not
    accept. It failed silently on every use."""
    parts, used = [], 0
    for path, text in written.items():
        if path == rel or used + len(text) > _WRITTEN_CHARS:
            continue
        parts.append(f"===== {path} (DÉJÀ ÉCRIT dans ce changement — final) =====\n{text}")
        used += len(text)
    if not parts:
        return ""
    return ("\nFichiers déjà écrits dans le cadre de ce même changement. Ils sont finaux :\n"
            "utilise exactement les noms, signatures, options de ligne de commande et clés de données\n"
            "qu'ils définissent — ne devine pas et n'invente pas les tiens.\n\n"
            + "\n".join(parts) + "\n")


def _write_change(change: dict, plan: dict, instruction: str, context: str,
                  current: str, error: str = "",
                  written: dict[str, str] | None = None) -> str:
    rel, action = change["path"], change.get("action", "edit")
    other = "\n".join(f"  - [{c.get('action')}] {c['path']}: {c.get('what', '')}"
                      for c in plan["changes"] if c["path"] != rel)
    fix = (f"\nLa version précédente de ce fichier a un problème qui doit être "
           f"corrigé :\n{error}\n") if error else ""
    shown = (f"Contenu actuel de {rel} :\n{current}" if current
             else "Ce fichier n'existe pas encore.")
    prompt = f"""Tu es un ingénieur senior qui modifie un projet existant.

Demande globale : {instruction}
Ce fichier : {rel} ({'créer un nouveau fichier' if action == 'create' else 'modifier le fichier existant'})
Que faire dans ce fichier : {change.get('what', '')}
Autres fichiers modifiés en même temps :
{other or '  (aucun)'}
{fix}{_written_block(written or {}, rel)}
Le reste du projet, pour référence :
{context}

{shown}

Règles pour le code :
- Tout ce que ce fichier importe, appelle ou lance depuis un autre fichier du projet doit
  correspondre exactement à ce fichier — noms, arguments, options de ligne de commande, clés de données.
- Ne jette jamais les erreurs du code que tu lances ou appelles : aucune sortie envoyée à
  DEVNULL sans journal, aucun succès rapporté sans vérifier qu'il s'est produit.
- Textes destinés à l'utilisateur et commentaires en français.

Renvoie UNIQUEMENT le nouveau contenu complet de {rel} — chaque ligne, pas seulement les
parties modifiées. Pas d'explication, pas de clôtures markdown, pas de placeholders comme
"reste du fichier inchangé".

Contenu de {rel} :"""
    resp = _get_model(MODEL_WRITER).generate_content(prompt)
    return _strip_fences(resp.text) + "\n"


def _review_interfaces(instruction: str, written: dict[str, str],
                       texts: dict[str, str], rules: str = "") -> dict[str, str]:
    """{path: problem} for files of this change that do not fit together.

    A syntax check passes two files that are each perfectly valid and cannot
    work with one another. This asks the model to read every file of the
    change side by side — plus the existing files they refer to — and name
    the mismatches: a flag one passes that the other does not accept, a
    function imported under a name that does not exist, a key written as one
    word and read as another."""
    if len(written) < 1:
        return {}
    shown, used = [], 0
    for path, text in written.items():
        shown.append(f"===== {path} (NOUVEAU/MODIFIÉ) =====\n{text}")
        used += len(text)
    # Existing files the changed ones mention by module or file name.
    for path, text in texts.items():
        if path in written or used > _WRITTEN_CHARS * 2:
            continue
        stem = Path(path).stem
        if any(stem and (stem in t) for t in written.values()):
            shown.append(f"===== {path} (EXISTANT, inchangé) =====\n{text}")
            used += len(text)
    # The project's rules and API list go in too. Without them the reviewer
    # saw a plugin calling player.show_quiz, could not find show_quiz in the
    # files it was shown (ui.py is too large to include), and reported a
    # problem that did not exist — a rewrite of a correct file for nothing.
    known = (f"RÈGLES DU PROJET ET API EXISTANTE DU PROJET — tout ce qui est listé "
             f"ici existe ; ne le signale pas comme manquant :\n{rules}\n\n") if rules else ""
    prompt = f"""Tu relis un changement de code avant sa livraison.
Demande qu'il met en œuvre : {instruction}

{known}{chr(10).join(shown)}

Vérifie UNIQUEMENT si ces fichiers fonctionnent ENSEMBLE : chaque import se résout en un nom
qui existe, chaque appel correspond aux paramètres de l'appelé, chaque option de ligne de commande
passée à un autre fichier est une que l'analyseur d'arguments de ce fichier accepte, chaque
clé de données écrite est la clé qui est lue, chaque chemin de fichier pointe vers un fichier
qui existe. Ignore le style. Ne rapporte que ce que tu peux montrer dans le code
ci-dessus — jamais une fonction que tu n'as simplement pas pu voir.

Renvoie UNIQUEMENT du JSON : {{"problems": [{{"path": "fichier qui doit changer", "problem": "ce qui ne va pas et exactement comment le corriger"}}]}}
Renvoie {{"problems": []}} quand tout va ensemble.

JSON:"""
    resp = _get_model(MODEL_PLANNER).generate_content(prompt)
    out: dict[str, str] = {}
    for item in (_json_object(resp.text).get("problems") or []):
        if isinstance(item, dict) and item.get("path") in written and item.get("problem"):
            out[item["path"]] = (out.get(item["path"], "") + " " + str(item["problem"])).strip()
    return out


def _syntax_error(rel: str, text: str) -> str:
    """'' when the file parses, else the error. Only formats that can be
    checked without running anything."""
    try:
        if rel.endswith(".py"):
            compile(text, rel, "exec")
        elif rel.endswith(".json"):
            json.loads(text)
    except SyntaxError as e:
        return f"{type(e).__name__}: {e.msg} (ligne {e.lineno})"
    except ValueError as e:
        return f"JSON invalide : {e}"
    return ""


_BRIEF_DIR = BASE_DIR / "config" / "project_briefs"


def _project_brief(folder: Path, context: str, stack: dict, player=None) -> str:
    """How this project works, written by the model once and cached.

    A project without an AGENTS.md still has rules — how its parts connect,
    where new features go, what runs where — they are just not written down.
    Every file the model writes is better for knowing them, so they are worked
    out first, from the whole project at once, and kept until the project's
    files change. Kept in this app's config folder, not in the user's project."""
    from core.code_checks import fingerprint
    key = hashlib.sha1(str(folder).lower().encode()).hexdigest()[:16]
    cache = _BRIEF_DIR / f"{key}.json"
    fp = fingerprint(folder)
    try:
        saved = json.loads(cache.read_text(encoding="utf-8"))
        if saved.get("fingerprint") == fp and saved.get("brief"):
            _log(player, "J'utilise ce que j'ai appris sur ce projet la dernière fois.")
            return saved["brief"]
    except (OSError, ValueError):
        pass
    _log(player, "Étude du fonctionnement de ce projet…")
    prompt = f"""Tu es un ingénieur senior qui rejoint ce projet. Étudie-le et écris les
règles qu'un autre ingénieur doit suivre pour le modifier SANS le casser. Écris en français.

{context}

Écris au plus 60 lignes de Markdown, spécifiques à CE projet — pas de conseils génériques :
- Architecture : les parties principales, ce que chacune fait, comment elles se connectent et dans quel
  ordre les choses tournent (démarrage, threads/processus/boucles d'événements, flux des requêtes).
- Points d'extension : comment une nouvelle fonctionnalité du type habituel s'ajoute ici (une nouvelle
  route, un composant, une commande, un plugin, un modèle, un écran…) — quels fichiers, quelle
  étape d'enregistrement, quels aides existants réutiliser.
- Contraintes d'exécution faciles à casser : threading, async, état global,
  règles du thread UI, configuration et secrets, emplacements de fichiers.
- Conventions : nommage, gestion d'erreurs, journalisation, style de tests.
- Choses qui existent déjà et doivent être réutilisées plutôt que reconstruites.

Markdown:"""
    try:
        brief = _strip_fences(_get_model(MODEL_PLANNER).generate_content(prompt).text)
    except Exception as e:
        _log(player, f"Impossible d'étudier le projet : {str(e)[:150]}")
        return ""
    brief = "## Comment fonctionne ce projet (étudié depuis son code)\n\n" + brief.strip()
    try:
        _BRIEF_DIR.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps({"folder": str(folder), "fingerprint": fp,
                                     "brief": brief}), encoding="utf-8")
    except OSError:
        pass
    return brief


def _refresh_brief(folder: Path) -> None:
    """Mark a cached study as current for the project as it now stands."""
    try:
        from core.code_checks import fingerprint
        key = hashlib.sha1(str(folder).lower().encode()).hexdigest()[:16]
        cache = _BRIEF_DIR / f"{key}.json"
        saved = json.loads(cache.read_text(encoding="utf-8"))
        saved["fingerprint"] = fingerprint(folder)
        cache.write_text(json.dumps(saved), encoding="utf-8")
    except (OSError, ValueError, ImportError):
        pass


def _blame(output: str, written: dict[str, str]) -> list[str]:
    """Which changed files a failing test run points at — the ones its output
    names, or, when it names none, every changed source file."""
    named = [r for r in written if r in output or Path(r).name in output]
    if named:
        return named
    code = [r for r in written if Path(r).suffix not in (".md", ".txt", ".rst")]
    return code[:4]


def _test_and_fix(folder: Path, written: dict[str, str], changes: list,
                  plan: dict, instruction: str, context: str, player,
                  stack: dict | None = None, originals: dict | None = None,
                  baseline: dict | None = None) -> dict:
    """Check the written files — syntax for every format, safe imports, the
    project's own tests against how they stood before, and any profile's
    rules — rewrite whatever fails, repeat. Returns what still fails."""
    try:
        from core.code_checks import (detect_stack, run_tests, runtime_problems,
                                      static_problems, test_regressions)
    except Exception as e:
        _log(player, f"Tests indisponibles : {str(e)[:120]}")
        return {}
    stack = stack or detect_stack(folder)
    originals = originals or {}
    _update("testing")
    problems: dict[str, str] = {}
    for round_no in range(_TEST_ROUNDS + 1):
        _log(player, "Test des fichiers modifiés…")
        problems = static_problems(folder, written, stack)
        # A file already failing a rule is rewritten anyway; running it first
        # would only spend up to half a minute watching it freeze.
        to_run = {r: t for r, t in written.items() if r not in problems}
        for rel, p in runtime_problems(folder, to_run, originals, stack,
                                       log=lambda m: _log(player, m)).items():
            problems[rel] = (problems.get(rel, "") + " " + p).strip()
        if stack.get("test_cmd") and not problems:
            _log(player, f"Exécution des tests propres du projet ({stack['test_name']})…")
            broke = test_regressions(baseline, run_tests(folder, stack))
            if broke:
                for rel in _blame(broke, written):
                    problems[rel] = (problems.get(rel, "") + " " + broke).strip()
            else:
                _log(player, "Les tests du projet passent comme avant.")
        problems = {r: p for r, p in problems.items() if r in written}
        if not problems:
            _log(player, "Tous les fichiers modifiés ont passé leurs tests.")
            return {}
        for rel, p in problems.items():
            _update(file=rel, file_state="broken")
            _log(player, f"Test échoué — {rel} : {p[:220]}")
        if round_no == _TEST_ROUNDS:
            break
        for rel, p in problems.items():
            c = next((x for x in changes if x["path"] == rel), None)
            if c is None:
                continue
            _update(file=rel, file_state="fixing")
            _log(player, f"Correction de {rel}…")
            try:
                new = _write_change(c, plan, instruction, context, written[rel],
                                    error=p, written=written)
            except Exception as e:
                _log(player, f"Correction échouée pour {rel} : {str(e)[:150]}")
                continue
            why = _rejected(rel, written[rel], new) or (
                "il ne s'analyse pas" if _syntax_error(rel, new) else "")
            if why:
                _log(player, f"Version précédente de {rel} conservée : {why}.")
                continue
            (folder / rel).write_text(new, encoding="utf-8", newline="")
            written[rel] = new
            _update(file=rel, file_state="done")
    return problems


def _improve_folder(folder: Path, instruction: str, player=None) -> str:
    """Plan, back up, write, check, fix, register undo. Runs to completion and
    returns the summary; the caller decides whether that is on a thread."""
    started = time.monotonic()
    provider = _coding_provider()
    who = provider.partition("@")[2] or provider or "les modèles de requêtes en arrière-plan"
    _log(player, f"Amélioration de '{folder.name}' avec {who}…")

    _update("reading")
    tree, texts, outlines = _scan(folder)
    if not texts:
        return f"Je n'ai trouvé aucun fichier source lisible dans '{folder.name}', monsieur."
    _log(player, f"Lu {len(texts)} fichiers sur {len(tree)}"
                 + (f", plan de {len(outlines)} gros fichiers." if outlines else "."))
    context = _context(tree, texts, _CONTEXT_CHARS, outlines)
    # Understand the project before touching it: what it is, its own rules,
    # and — when it has no rules file — a brief written once and cached.
    stack, baseline = None, None
    try:
        from core.code_checks import (describe_stack, detect_stack, project_guide,
                                      rules_file, run_tests)
        stack = detect_stack(folder)
        _log(player, f"Projet : {describe_stack(stack)}")
        guide = project_guide(folder, stack)
        rf = rules_file(folder)
        if rf is not None:
            _log(player, f"Règles du projet lues ({rf.name}).")
        else:
            brief = _project_brief(folder, context, stack, player)
            if brief:
                guide = brief + "\n\n" + guide
        if stack.get("test_cmd"):
            # How the tests stand BEFORE the change, so afterwards only
            # failures the change caused are blamed on it.
            _log(player, f"Exécution des tests du projet d'abord ({stack['test_name']})…")
            baseline = run_tests(folder, stack)
            if baseline and not baseline["ok"]:
                _log(player, f"{len(baseline['failed']) or 'Certains'} test(s) échouent déjà "
                             f"avant tout changement ; ils ne lui seront pas imputés.")
    except Exception as e:
        guide = ""
        _log(player, f"Impossible d'étudier le projet : {str(e)[:150]}")
    if guide:
        # In front of everything else, because it decides HOW the code must
        # be written — the files only show what is already there.
        context = ("RÈGLES DU PROJET — chaque changement doit les suivre exactement :\n"
                   f"{guide}\n\n{context}")

    _update("planning")
    _log(player, "Planification des changements…")
    try:
        plan = _plan_changes(folder, instruction, context)
    except Exception as e:
        return f"La planification a échoué, monsieur : {str(e)[:200]}"

    from core.code_checks import Protection
    protection = Protection(folder)
    changes = []
    for c in plan.get("changes") or []:
        if not isinstance(c, dict):
            continue
        rel = _safe_rel(folder, c.get("path", ""))
        if rel is None:
            _log(player, f"Chemin hors du dossier ignoré : {c.get('path')!r}")
            continue
        why = protection.reason(rel)
        if why:
            _log(player, f"Refus de toucher {rel} : {why}.")
            continue
        if any(x["path"] == rel for x in changes):
            continue
        action = "edit" if (folder / rel).exists() else "create"
        if action == "edit" and rel not in texts:
            _log(player, f"{rel} ignoré : pas un fichier texte que je peux modifier en sécurité.")
            continue
        changes.append({**c, "path": rel, "action": action})
    changes = changes[:_MAX_CHANGES]
    plan["changes"] = changes
    summary = str(plan.get("summary") or "").strip()
    if not changes:
        return summary or "Je n'ai pas pu déterminer de changement à faire, monsieur."
    with _state_lock:
        if _JOB:                  # absent when called outside a background job
            _JOB["files"] = {c["path"]: {"action": c["action"],
                                         "what": str(c.get("what", "")),
                                         "state": "waiting"} for c in changes}
            _JOB["summary"] = summary
    _update("writing")
    _log(player, f"Plan : {summary}")
    for c in changes:
        _log(player, f"  {c['action']:6} {c['path']}")

    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = folder / _BACKUP_DIR / stamp
    edited: list[str] = []
    created: list[str] = []
    written: dict[str, str] = {}

    for c in changes:
        rel = c["path"]
        target = folder / rel
        current = texts.get(rel, "")
        _update(file=rel, file_state="writing")
        _log(player, f"Écriture de {rel}…")
        try:
            new = _write_change(c, plan, instruction, context, current,
                                written=written)
        except Exception as e:
            _update(file=rel, file_state="failed")
            _log(player, f"Impossible d'écrire {rel} : {str(e)[:150]}")
            continue
        why = _rejected(rel, current, new)
        if why:
            _update(file=rel, file_state="skipped")
            _log(player, f"{rel} conservé tel quel — {why}.")
            continue
        if c["action"] == "edit":
            dest = backup / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target, dest)
            edited.append(rel)
        else:
            created.append(rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(new, encoding="utf-8", newline="")
        written[rel] = new
        _update(file=rel, file_state="done")

    if not written:
        return ("J'ai planifié le changement mais je n'ai pu en écrire aucune partie, monsieur. "
                "Rien dans le dossier n'a été touché.")

    # Check that the files fit each other, then that each one parses.
    _update("checking")
    _log(player, "Vérification que les fichiers modifiés vont ensemble…")
    try:
        mismatched = _review_interfaces(instruction, written, texts, rules=guide)
    except Exception as e:
        mismatched = {}
        _log(player, f"Relecture inter-fichiers ignorée : {str(e)[:150]}")
    for rel, problem in mismatched.items():
        _update(file=rel, file_state="fixing")
        _log(player, f"Correction de {rel} : {problem[:160]}")
        c = next(x for x in changes if x["path"] == rel)
        try:
            new = _write_change(c, plan, instruction, context, written[rel],
                                error=problem, written=written)
        except Exception as e:
            _log(player, f"Correction échouée pour {rel} : {str(e)[:150]}")
            continue
        why = _rejected(rel, written[rel], new)
        if why:
            _log(player, f"Version précédente de {rel} conservée — {why}.")
        else:
            (folder / rel).write_text(new, encoding="utf-8", newline="")
            written[rel] = new
        _update(file=rel, file_state="done")
    if not mismatched:
        _log(player, "Les fichiers modifiés vont ensemble.")

    for round_no in range(_FIX_ROUNDS + 1):
        broken = {rel: err for rel, text in written.items()
                  if (err := _syntax_error(rel, text))}
        if not broken or round_no == _FIX_ROUNDS:
            break
        for rel, err in broken.items():
            _update(file=rel, file_state="fixing")
            _log(player, f"Correction de {rel} : {err}")
            c = next(x for x in changes if x["path"] == rel)
            try:
                new = _write_change(c, plan, instruction, context,
                                    written[rel], error=err, written=written)
            except Exception as e:
                _log(player, f"Correction échouée pour {rel} : {str(e)[:150]}")
                continue
            why = _rejected(rel, written[rel], new)
            if why:
                _log(player, f"Version précédente de {rel} conservée — {why}.")
            else:
                (folder / rel).write_text(new, encoding="utf-8", newline="")
                written[rel] = new
            _update(file=rel, file_state="done")
    still_broken = [rel for rel, text in written.items() if _syntax_error(rel, text)]
    for rel in still_broken:
        _update(file=rel, file_state="broken")

    # Test the result the way the app will use it, and fix what fails.
    failing = _test_and_fix(folder, written, changes, plan, instruction,
                            context, player, stack=stack, originals=texts,
                            baseline=baseline)

    def restore() -> str:
        for rel in edited:
            try:
                shutil.copy2(backup / rel, folder / rel)
            except OSError:
                pass
        for rel in created:
            try:
                (folder / rel).unlink()
            except OSError:
                pass
        return f"'{folder.name}' remis comme avant le changement."

    try:
        from core.undo import push_undo
        push_undo(f"changements dans {folder.name}", restore)
    except Exception:
        pass

    # What was learned about the project still holds after a change made
    # within its rules — without this, every job would invalidate the study
    # and pay for it again on the next request.
    _refresh_brief(folder)

    _open_vscode(folder)
    took = time.monotonic() - started
    parts = []
    if edited:
        parts.append(f"modifié {len(edited)} fichier{'s' if len(edited) != 1 else ''} "
                     f"({', '.join(edited)})")
    if created:
        parts.append(f"créé {len(created)} ({', '.join(created)})")
    msg = f"'{folder.name}' terminé en {took:.0f} s : {' et '.join(parts)}."
    if summary:
        msg += f" {summary}"
    if still_broken:
        msg += f" Ceux-ci ont toujours des erreurs de syntaxe : {', '.join(still_broken)}."
    if failing:
        msg += (" Ceux-ci échouent toujours à leur test et demandent un coup d'œil : "
                + "; ".join(f"{r} — {p[:160]}" for r, p in failing.items()) + ".")
    elif written:
        msg += " Chaque fichier modifié s'est chargé et a passé son test."
    if edited:
        msg += f" Les originaux sont dans {_BACKUP_DIR}/{stamp} ; dis 'undo' pour les restaurer."
    else:
        msg += " Dis 'undo' pour retirer les nouveaux fichiers."
    _log(player, msg)
    return msg


def _start_improve(folder_raw: str, instruction: str, speak=None, player=None) -> str:
    """Start a folder job in the background and answer at once.

    A job reads the whole project and writes several files, each a minute or
    more from a reasoning model. Holding the voice connection's tool call open
    for that long leaves the assistant mute for the duration — so the job runs
    on its own thread, the assistant says it has started, and the result is
    handed back into the conversation when it is ready."""
    global _job_name
    folder = _resolve_folder(folder_raw)
    if folder is None:
        return ("Il me faut un dossier de projet pour ça, monsieur — déposes-en un dans la boîte de téléversement, "
                "ou dis-moi son chemin.")
    why = _refusal(folder)
    if why:
        return why
    if not _job_lock.acquire(blocking=False):
        return f"Je travaille encore sur '{_job_name}', monsieur. Un dossier à la fois."
    _job_name = folder.name

    who = _coding_provider().partition("@")[2] or "le modèle de code"
    _new_job(folder, who, instruction, player, kind="improve")
    return _run_job(lambda: _improve_folder(folder, instruction, player),
                    folder.name, who, speak, player)


def _run_job(job, name: str, who: str, speak=None, player=None) -> str:
    """Run a coding job on its own thread and answer the tool call at once.

    Both kinds of job take minutes. Run inside the tool call, they held the
    voice connection's receive loop for the whole time: the assistant could not
    answer anything said meanwhile, and a connection left waiting that long is
    one the server may drop. So the call returns straight away, the panel shows
    the work, and the result comes back into the conversation when it is done.
    The caller must already hold `_job_lock`; it is released here."""
    def work():
        status = "done"
        try:
            result = job()
            with _state_lock:
                wrote = any(f.get("state") == "done" for f in _JOB["files"].values())
            if not wrote:
                status = "nothing changed"
            elif ("pas pu entièrement corriger" in result or "je n'ai pas pu" in result.lower()
                  or "échouent toujours à leur test" in result):
                status = "finished with problems"
        except Exception as e:
            status = "failed"
            result = f"Le travail de code sur '{name}' a échoué : {type(e).__name__} : {str(e)[:200]}"
            _log(player, result)
        finally:
            _job_lock.release()
        _update(status, result=result, finished=time.time())
        if speak:
            speak(f"[DEV_AGENT_DONE] {result[:900]} | Dis brièvement à l'utilisateur, en une "
                  f"ou deux phrases, ce qui a été fait. Ne lis pas les chemins de fichiers à voix haute.")

    threading.Thread(target=work, daemon=True, name="dev_agent-job").start()
    # Kept short on purpose: this is what the assistant turns into speech, and
    # every word here is time before the user hears anything.
    return (f"[STARTED] L'agent de code ({who}) travaille maintenant sur "
            f"'{name}' en arrière-plan ; la progression est à l'écran. Dis UNE "
            f"phrase courte disant que ça a commencé et que tu le lui diras quand ce sera "
            f"terminé. Rien d'autre.")


def _start_build(description: str, language: str, project_name: str,
                 timeout: int, speak=None, player=None) -> str:
    """A new project, built in the background like a folder job."""
    global _job_name
    if not _job_lock.acquire(blocking=False):
        return f"Je travaille encore sur '{_job_name}', monsieur. Un travail à la fois."
    name = re.sub(r"[^\w\-]", "_", project_name) if project_name else "nouveau projet"
    _job_name = name
    who = _coding_provider().partition("@")[2] or "le modèle de code"
    _new_job(PROJECTS_DIR / name, who, description, player, kind="build")
    return _run_job(lambda: _build_project(description, language, project_name,
                                           timeout, speak=None, player=player),
                    name, who, speak, player)


def dev_agent(
    parameters: dict,
    response=None,
    player=None,
    session_memory=None,
    speak=None,
) -> str:
    p            = parameters or {}
    description  = p.get("description", "").strip()
    mode         = str(p.get("mode") or "").strip().lower()
    folder       = str(p.get("folder") or "").strip()
    if mode == "status":
        return _status_report()
    if mode == "improve" or (folder and mode != "build"):
        if not description:
            return "Dis-moi quoi changer dans le dossier, monsieur."
        return _start_improve(folder, description, speak=speak, player=player)
    language     = p.get("language", "python").strip()
    project_name = p.get("project_name", "").strip()
    timeout      = int(p.get("timeout", 30))

    if not description:
        return "Décris-moi le projet que tu veux que je construise, monsieur."

    return _start_build(description, language, project_name, timeout,
                        speak=speak, player=player)


# ── Tool declaration (auto-discovered by core/action_loader.py) ──────────────
TOOL = {
    "name": "dev_agent",
    "description": (
        "L'agent de code, tournant sur le modèle de code choisi par l'utilisateur. "
        "mode='improve' modifie un dossier de projet EXISTANT — celui téléversé ou "
        "un chemin qu'il nomme : corrige des bugs, ajoute des fonctionnalités, refactorise. Quand un dossier est "
        "téléversé, TOUTE demande d'ajouter, créer ou changer quelque chose est improve. "
        "Les deux modes tournent en arrière-plan avec la progression à l'écran. "
        "mode='build' crée un tout nouveau projet autonome, uniquement quand aucun "
        "dossier n'est visé. mode='status' rapporte ce que l'agent de code fait ou "
        "a fait — utilise-le chaque fois que l'utilisateur demande des nouvelles du travail de code. "
        "Avant d'appeler avec improve ou build, dis D'ABORD une phrase courte disant que "
        "tu le confies à l'agent de code, puis appelle-le dans le même tour."),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "description": {
                "type": "STRING",
                "description": "build : ce que le projet doit faire. improve : quoi changer dans le dossier, dans les mots de l'utilisateur"
            },
            "mode": {
                "type": "STRING",
                "description": "'improve' pour modifier un dossier existant, 'build' pour un nouveau projet, 'status' pour demander ce que l'agent de code fait ou a fait"
            },
            "folder": {
                "type": "STRING",
                "description": "improve uniquement : le chemin du dossier. Laisse vide pour utiliser le dossier dans la boîte de téléversement"
            },
            "language": {
                "type": "STRING",
                "description": "Langage de programmation (défaut : python)"
            },
            "project_name": {
                "type": "STRING",
                "description": "Nom optionnel du dossier de projet"
            },
            "timeout": {
                "type": "INTEGER",
                "description": "Délai d'exécution en secondes (défaut : 30)"
            }
        },
        "required": [
            "description"
        ]
    },
    "handler": dev_agent,
}
