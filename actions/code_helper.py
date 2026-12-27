import subprocess
import sys
import json
import re
import time
from pathlib import Path


def get_base_dir():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent

BASE_DIR           = get_base_dir()
API_CONFIG_PATH    = BASE_DIR / "config" / "api_keys.json"
DESKTOP            = Path.home() / "Desktop"
MAX_BUILD_ATTEMPTS = 3
# Model choice lives in core/gemini.py, and so does the timeout and the
# fallback ladder. Writing a model name here is what left this file hanging
# forever whenever that one alias was unwell.
from core import gemini


def _get_api_key() -> str:
    with open(API_CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)["gemini_api_key"]


def _get_gemini(tier: str = gemini.SMART):
    """Writing and fixing code is the reasoning tier; a 60s deadline because a
    whole file can come back."""
    class _W:
        def generate_content(self, contents):
            resp = gemini.call(contents, tier=tier, timeout_ms=60000)
            if resp is None:
                raise RuntimeError("tous les modèles Gemini de l'échelle ont échoué")
            return resp

    return _W()


def _clean_code(text: str) -> str:
    text = text.strip()
    text = re.sub(r"^```[a-zA-Z]*\n?", "", text)
    text = re.sub(r"\n?```$", "", text)
    return text.strip()


def _resolve_save_path(output_path: str, language: str) -> Path:
    ext_map = {
        "python": ".py", "py": ".py",
        "javascript": ".js", "js": ".js",
        "typescript": ".ts", "ts": ".ts",
        "html": ".html", "css": ".css",
        "java": ".java", "cpp": ".cpp", "c": ".c",
        "bash": ".sh", "shell": ".sh", "powershell": ".ps1",
        "sql": ".sql", "json": ".json", "rust": ".rs", "go": ".go",
    }
    if output_path:
        p = Path(output_path)
        return p if p.is_absolute() else DESKTOP / p
    ext = ext_map.get((language or "python").lower(), ".py")
    return DESKTOP / f"jarvis_code{ext}"


def _read_file(file_path: str) -> tuple[str, str]:
    if not file_path:
        return "", "Aucun chemin de fichier fourni."
    p = Path(file_path)
    if not p.exists():
        return "", f"Fichier introuvable : {file_path}"
    try:
        return p.read_text(encoding="utf-8"), ""
    except Exception as e:
        return "", f"Impossible de lire le fichier : {e}"


def _save_file(path: Path, content: str) -> str:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return f"Enregistré dans : {path}"
    except Exception as e:
        return f"Impossible d'enregistrer : {e}"


def _preview(code: str, lines: int = 10) -> str:
    all_lines = code.splitlines()
    preview   = "\n".join(all_lines[:lines])
    suffix    = f"\n... ({len(all_lines) - lines} lignes de plus)" if len(all_lines) > lines else ""
    return preview + suffix


def _has_error(output: str) -> bool:
    error_signals = ["error", "exception", "traceback", "syntaxerror",
                     "nameerror", "typeerror", "stderr", "failed", "crash",
                     "erreur", "échec", "introuvable", "délai dépassé",
                     "aucun interpréteur"]
    return any(s in output.lower() for s in error_signals)


def _take_screenshot() -> Path | None:
    try:
        import pyautogui
        screenshot_path = Path.home() / "Desktop" / f"jarvis_debug_{int(time.time())}.png"
        screenshot = pyautogui.screenshot()
        screenshot.save(str(screenshot_path))
        print(f"[Code] 📸 Screenshot: {screenshot_path}")
        return screenshot_path
    except Exception as e:
        print(f"[Code] ⚠️ Screenshot failed: {e}")
        return None


def _image_to_base64(path: Path) -> str:
    import base64
    return base64.b64encode(path.read_bytes()).decode("utf-8")


_VALID_INTENTS = {"write", "edit", "explain", "run", "build", "screen_debug", "optimize"}


def _detect_intent(description: str, file_path: str, code: str) -> str:
    """
    Language-independent intent detection — NO fixed keyword list.
    Whatever language the user speaks, the description is classified by
    Gemini. If the API is unreachable, it falls back to language-agnostic
    structural hints (does the file exist on disk, was code provided).
    """
    desc        = (description or "").strip()
    file_exists = bool(file_path) and Path(file_path).exists()

    if desc:
        try:
            ctx = []
            if file_path:
                ctx.append(f"un chemin de fichier est fourni (existe sur le disque : {file_exists})")
            if code:
                ctx.append("un extrait de code en ligne est fourni")
            prompt = (
                "Classe une demande d'assistant de code en exactement UN mot d'intention.\n"
                "La demande peut être écrite dans N'IMPORTE QUELLE langue.\n\n"
                f"Demande : {desc}\n"
                + (f"Contexte : {'; '.join(ctx)}\n" if ctx else "")
                + "\nIntentions :\n"
                "  write        = créer du nouveau code de zéro\n"
                "  edit         = modifier un fichier existant\n"
                "  explain      = décrire ce que fait le code/fichier donné\n"
                "  run          = exécuter un fichier existant\n"
                "  build        = écrire du code, l'exécuter et itérer jusqu'à ce qu'il marche\n"
                "  screen_debug = analyser une erreur actuellement visible sur l'écran de l'utilisateur\n"
                "  optimize     = refactorer / nettoyer / accélérer du code existant\n\n"
                "Réponds UNIQUEMENT avec le mot d'intention, rien d'autre."
            )
            ans = _get_gemini().generate_content(prompt).text.strip().lower()
            ans = ans.strip("`'\". \n")
            if ans in _VALID_INTENTS:
                return ans
        except Exception as e:
            print(f"[Code] Intent classification failed ({e}) — structural fallback")

    # Structural fallback — not tied to any language
    if file_exists:
        return "edit" if desc else "explain"
    if code:
        return "explain"
    return "write"

def _write(description: str, language: str, output_path: str, player=None) -> tuple[str, Path]:
    lang  = language or "python"
    model = _get_gemini()

    prompt = f"""Tu es un développeur {lang} expert.
Écris du code {lang} propre, fonctionnel et bien commenté (commentaires en français) pour la description ci-dessous.

Rules:
- Renvoie UNIQUEMENT le code. Pas d'explication, pas de markdown, pas de backticks.
- Ajoute des commentaires utiles dans le code, en français.
- Gère correctement les erreurs et les cas limites.
- Utilise les bonnes pratiques modernes.

Description : {description}

Code:"""

    response = model.generate_content(prompt)
    code     = _clean_code(response.text)
    path     = _resolve_save_path(output_path, lang)
    _save_file(path, code)
    return code, path


def _fix_code(code: str, error_output: str, description: str) -> str:
    model  = _get_gemini()
    prompt = f"""Tu es un débogueur expert.
Le code ci-dessous a échoué avec l'erreur suivante. Corrige-le.
Renvoie UNIQUEMENT le code corrigé — pas d'explication, pas de markdown, pas de backticks.

Objectif d'origine : {description}

Error:
{error_output[:2000]}

Code cassé :
{code}

Code corrigé :"""

    response = model.generate_content(prompt)
    return _clean_code(response.text)


def _run_file(path: Path, args: list, timeout: int) -> str:
    interpreters = {
        ".py":  [sys.executable],
        ".js":  ["node"],
        ".ts":  ["ts-node"],
        ".sh":  ["bash"],
        ".ps1": ["powershell", "-File"],
        ".rb":  ["ruby"],
        ".php": ["php"],
    }
    interp = interpreters.get(path.suffix.lower())
    if not interp:
        return f"Aucun interpréteur pour {path.suffix}."

    try:
        result = subprocess.run(
            interp + [str(path)] + (args or []),
            capture_output=True, text=True,
            encoding="utf-8", errors="replace",
            timeout=timeout, cwd=str(path.parent)
        )
        output = result.stdout.strip()
        error  = result.stderr.strip()
        parts  = []
        if output: parts.append(f"Sortie :\n{output}")
        if error:  parts.append(f"Erreur standard :\n{error}")
        return "\n\n".join(parts) if parts else "Exécuté sans aucune sortie."

    except subprocess.TimeoutExpired:
        return f"Délai dépassé après {timeout} s."
    except FileNotFoundError:
        return f"Interpréteur introuvable : {interp[0]}."
    except Exception as e:
        return f"Erreur d'exécution : {e}"


def _build(description, language, output_path, args, timeout, speak=None, player=None) -> str:
    if not description:
        return "Décris-moi ce que tu veux que je construise, monsieur."

    if player:
        player.write_log("[Code] Construction démarrée...")

    lang = language or "python"

    try:
        code, path = _write(description, lang, output_path, player)
        print(f"[Code] ✅ Written: {path}")
    except Exception as e:
        msg = f"Impossible d'écrire le code initial : {e}"
        if speak: speak(msg)
        return msg

    last_output = ""
    for attempt in range(1, MAX_BUILD_ATTEMPTS + 1):
        print(f"[Code] 🔄 Attempt {attempt}/{MAX_BUILD_ATTEMPTS}")
        if player:
            player.write_log(f"[Code] Tentative {attempt}...")

        last_output = _run_file(path, args, timeout)

        if not _has_error(last_output):
            msg = (
                f"Construction terminée, monsieur. "
                f"Le code fonctionne après {attempt} tentative{'s' if attempt > 1 else ''}. "
                f"Enregistré dans {path}."
            )
            if speak: speak(msg)
            return f"{msg}\n\nSortie :\n{last_output}"

        print(f"[Code] ⚠️ Error on attempt {attempt}, fixing...")
        if player:
            player.write_log(f"[Code] Correction (tentative {attempt})...")

        try:
            code = _fix_code(code, last_output, description)
            _save_file(path, code)
        except Exception as e:
            msg = f"Impossible de corriger le code à la tentative {attempt} : {e}"
            if speak: speak(msg)
            return msg

    msg = (
        f"Je n'ai pas pu construire une version fonctionnelle après {MAX_BUILD_ATTEMPTS} tentatives, monsieur. "
        f"La dernière erreur était : {last_output[:200]}"
    )
    if speak: speak(msg)
    return f"{msg}\n\nDernier code enregistré dans : {path}"

def _write_action(description, language, output_path, player) -> str:
    if not description:
        return "Décris-moi ce que tu veux que j'écrive, monsieur."
    if player:
        player.write_log("[Code] Écriture du code...")
    try:
        code, path = _write(description, language, output_path, player)
        print(f"[Code] ✅ Written: {path}")
        return f"Code écrit. Enregistré dans : {path}\n\nAperçu :\n{_preview(code)}"
    except Exception as e:
        return f"Impossible de générer le code : {e}"


def _edit_action(file_path, instruction, player) -> str:
    if not file_path:
        return "Fournis un chemin de fichier à modifier, monsieur."
    if not instruction:
        return "Décris-moi le changement à faire, monsieur."

    content, err = _read_file(file_path)
    if err:
        return err

    if player:
        player.write_log("[Code] Modification du fichier...")

    model  = _get_gemini()
    prompt = f"""Tu es un éditeur de code expert.
Applique le changement suivant au code ci-dessous.
Renvoie UNIQUEMENT le code complet mis à jour — pas d'explication, pas de markdown, pas de backticks.

Changement : {instruction}

Code d'origine :
{content}

Code mis à jour :"""

    try:
        response = model.generate_content(prompt)
        edited   = _clean_code(response.text)
    except Exception as e:
        return f"Impossible de modifier le code : {e}"

    status = _save_file(Path(file_path), edited)
    print(f"[Code] ✅ Edited: {file_path}")
    return f"Fichier modifié. {status}\n\nAperçu :\n{_preview(edited)}"


def _explain_action(file_path, code, player) -> str:
    if file_path and not code:
        code, err = _read_file(file_path)
        if err:
            return err
    if not code:
        return "Fournis du code ou un chemin de fichier à expliquer, monsieur."

    if player:
        player.write_log("[Code] Analyse du code...")

    model  = _get_gemini()
    prompt = f"""Explique ce que fait ce code dans un langage simple et clair, en français.
Concentre-toi sur : ce qu'il fait, comment il marche, et tout détail important.
Sois concis — 3 à 6 phrases maximum.

Code:
{code[:4000]}

Explication :"""

    try:
        response = model.generate_content(prompt)
        return response.text.strip()
    except Exception as e:
        return f"Impossible d'expliquer le code : {e}"


def _run_action(file_path, args, timeout, player) -> str:
    if not file_path:
        return "Fournis un chemin de fichier à exécuter, monsieur."
    p = Path(file_path)
    if not p.exists():
        return f"Fichier introuvable : {file_path}"
    if player:
        player.write_log(f"[Code] Exécution de {p.name}...")
    return _run_file(p, args, timeout)


def _optimize_action(file_path, code, language, output_path, player) -> str:

    if file_path and not code:
        code, err = _read_file(file_path)
        if err:
            return err
    if not code:
        return "Fournis du code ou un chemin de fichier à optimiser, monsieur."

    if player:
        player.write_log("[Code] Optimisation du code...")

    lang  = language or "python"
    model = _get_gemini()

    prompt = f"""Tu es un développeur {lang} expert et relecteur de code.
Optimise le code suivant pour :
1. Performance — éliminer les opérations inutiles, utiliser des structures de données efficaces
2. Lisibilité — noms de variables clairs, formatage correct, structure logique
3. Bonnes pratiques — patterns {lang} modernes, gestion d'erreurs, annotations de type si applicable
4. Retirer le code mort, les commentaires redondants et la complexité inutile

Renvoie UNIQUEMENT le code optimisé — pas d'explication, pas de markdown, pas de backticks.

Code d'origine :
{code[:6000]}

Code optimisé :"""

    try:
        response  = model.generate_content(prompt)
        optimized = _clean_code(response.text)
    except Exception as e:
        return f"Impossible d'optimiser le code : {e}"

    # Kaydet
    if file_path:
        save_path = Path(file_path)
    else:
        save_path = _resolve_save_path(output_path, lang)

    status = _save_file(save_path, optimized)
    print(f"[Code] ✅ Optimized: {save_path}")

    original_lines  = len(code.splitlines())
    optimized_lines = len(optimized.splitlines())
    diff = original_lines - optimized_lines

    return (
        f"Code optimisé. {status}\n"
        f"Lignes : {original_lines} → {optimized_lines} "
        f"({'−' if diff > 0 else '+'}{abs(diff)} lignes)\n\n"
        f"Aperçu :\n{_preview(optimized)}"
    )


def _screen_debug_action(description, file_path, player, speak=None) -> str:

    if player:
        player.write_log("[Code] Capture d'écran pour analyse...")

    print("[Code] 📸 Capturing screen for debug...")


    screenshot_path = _take_screenshot()
    if not screenshot_path:
        return "Impossible de prendre une capture d'écran, monsieur. Vérifie que PyAutoGUI est installé."


    file_content = ""
    if file_path:
        file_content, err = _read_file(file_path)
        if err:
            print(f"[Code] ⚠️ Could not read file: {err}")

    try:
        from google.genai import types

        image_bytes  = screenshot_path.read_bytes()
        image_base64 = _image_to_base64(screenshot_path)

        user_question = description or "Quelle erreur ou quel problème vois-tu à l'écran ? Comment le corriger ?"

        context = ""
        if file_content:
            context = f"\n\nVoici en plus le contenu du fichier concerné :\n```\n{file_content[:4000]}\n```"

        analysis_prompt = f"""Tu es un programmeur et débogueur expert qui analyse une capture d'écran. Réponds en français.

Question de l'utilisateur : {user_question}{context}

S'il te plaît :
1. Identifie les erreurs, exceptions ou problèmes visibles à l'écran
2. Explique ce qui cause le problème en termes simples
3. Fournis une correction ou solution concrète
4. S'il y a du code visible, montre la version corrigée

Sois précis et actionnable. Si tu vois un message d'erreur, cite-le exactement."""

        contents = [
            types.Part.from_bytes(data=image_bytes, mime_type="image/png"),
            analysis_prompt,
        ]

        response = gemini.call(contents, tier=gemini.SMART, timeout_ms=45_000)
        if response is None:
            return "Monsieur, je n'ai pas pu joindre Gemini pour analyser cette capture d'écran."

        analysis = (response.text or "").strip()
        print(f"[Code] ✅ Screen analysis complete")

        try:
            screenshot_path.unlink()
        except Exception:
            pass

        if file_path and file_content:

            code_match = re.search(r"```[a-zA-Z]*\n(.*?)```", analysis, re.DOTALL)
            if code_match:
                fixed_code = code_match.group(1).strip()
                save_path  = Path(file_path)
                _save_file(save_path, fixed_code)
                analysis += f"\n\n✅ Le code corrigé a été enregistré dans : {file_path}"
                print(f"[Code] ✅ Fixed code saved: {file_path}")

        return analysis

    except Exception as e:

        try:
            screenshot_path.unlink()
        except Exception:
            pass
        return f"L'analyse de l'écran a échoué : {e}"


def code_helper(
    parameters: dict,
    response=None,
    player=None,
    session_memory=None,
    speak=None
) -> str:
    """
    Called from main.py.

    parameters:
        action      : write | edit | explain | run | build | screen_debug | optimize | auto
        description : What the code should do / what change to make / what problem to analyze
        language    : Langage de programmation (défaut : python)
        output_path : Where to save — user specifies full path or filename
        file_path   : Path to existing file (edit / explain / run / build / optimize)
        code        : Raw code string (explain/optimize without a file)
        args        : CLI argument list for run/build
        timeout     : Délai d'exécution en secondes (défaut : 30)
    """
    p           = parameters or {}
    action      = p.get("action", "auto").lower().strip()
    description = p.get("description", "").strip()
    language    = p.get("language", "python").strip()
    output_path = p.get("output_path", "").strip()
    file_path   = p.get("file_path", "").strip()
    code        = p.get("code", "").strip()
    args        = p.get("args", [])
    timeout     = int(p.get("timeout", 30))

    if action == "auto":
        action = _detect_intent(description, file_path, code)
        print(f"[Code] 🤖 Auto-detected: {action}")

    if action == "write":
        return _write_action(description, language, output_path, player)

    elif action == "edit":
        return _edit_action(
            file_path,
            description or p.get("instruction", ""),
            player
        )

    elif action == "explain":
        return _explain_action(file_path, code, player)

    elif action == "run":
        return _run_action(file_path, args, timeout, player)

    elif action == "build":
        return _build(description, language, output_path, args, timeout, speak, player)

    elif action == "optimize":
        return _optimize_action(file_path, code, language, output_path, player)

    elif action == "screen_debug":
        return _screen_debug_action(description, file_path, player, speak)

    else:
        return f"Action inconnue : '{action}'. Utilise write, edit, explain, run, build, optimize ou screen_debug."


# ── Tool declaration (auto-discovered by core/action_loader.py) ──────────────
TOOL = {
    "name": "code_helper",
    "description": "Écrit, modifie, explique, exécute ou construit des fichiers de code.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "write | edit | explain | run | build | auto (défaut : auto)"
            },
            "description": {
                "type": "STRING",
                "description": "Ce que le code doit faire ou quel changement apporter"
            },
            "language": {
                "type": "STRING",
                "description": "Langage de programmation (défaut : python)"
            },
            "output_path": {
                "type": "STRING",
                "description": "Où enregistrer le fichier"
            },
            "file_path": {
                "type": "STRING",
                "description": "Chemin du fichier existant pour edit/explain/run/build"
            },
            "code": {
                "type": "STRING",
                "description": "Code brut pour explain"
            },
            "args": {
                "type": "STRING",
                "description": "Arguments CLI pour run/build"
            },
            "timeout": {
                "type": "INTEGER",
                "description": "Délai d'exécution en secondes (défaut : 30)"
            }
        },
        "required": [
            "action"
        ]
    },
    "handler": code_helper,
}
