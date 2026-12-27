"""
JARVIS action — open an application, and know whether it actually opened.

WHAT WAS WRONG WITH THIS FILE
    It answered "Opened Spotify." whenever its launcher returned True, and on
    Windows the launcher returned True immediately after

        subprocess.Popen(app_name, shell=True)

    which succeeds because a SHELL started — not because an application did. A
    misspelling, an app that was never installed, an installer that moved:
    every one of them produced "Opened Spotify.", said out loud, while nothing
    appeared on screen.

    The same line was also a command injection. `shutil.which(name.split(".")[0])`
    passed "notepad.exe & whoami" because `which("notepad")` succeeds, and the
    whole string then went to a shell unquoted. Verified before it was changed.

WHAT IT DOES NOW
    * No shell, anywhere. Executables are resolved to a path and started as an
      argument vector; URI schemes go through the OS handler.
    * It watches the process table for a NEW process answering to the name, and
      only says `done` when one appears. When none does, it says `unverified`
      and the assistant tells the user it could not confirm — which is true,
      and is something they can act on.
    * It answers in milliseconds and verifies behind that, so asking to open
      something no longer costs the conversation one to four seconds.

WHY IT IS NOT A LIST OF APPLICATIONS
    Nothing here knows in advance what exists. Verification asks the running
    machine what appeared; matching compares against whatever is running. The
    alias map in core/appidentity.py covers the handful of names that differ
    BETWEEN OPERATING SYSTEMS and restricts nothing — every other name falls
    through untouched, which is what makes software nobody here has heard of
    work exactly as well as the software we have.
"""
import os
import platform
import re
import shutil
import subprocess
import threading
import time
from typing import Optional

from core import appidentity, installed_apps, outcome
from core.lazyimport import LazyModule, installed
from memory.config_manager import get_assistant_name

_PYAUTOGUI = installed("pyautogui")
pyautogui = LazyModule("pyautogui")

_SYSTEM = platform.system()          # "Windows" | "Darwin" | "Linux"

# How long to keep watching for the application to appear. Chosen from the two
# ends of the range rather than the middle: a text editor is up in a fraction
# of a second, a game launcher can take ten, and a limit that suits the first
# reports the second as broken.
_LAUNCH_TIMEOUT = 12.0

# Nothing here is a keyword list. The Start-Menu / Spotlight fallback types the
# name and presses Enter, which is what a person does, and works in every
# language the desktop is running in.
_SEARCH_SETTLE = 0.8


# ─────────────────────────────────────────────────────────────────────────────
#  Per-OS launching — no shell on any path
# ─────────────────────────────────────────────────────────────────────────────
def _from_catalog(app_name: str) -> Optional[bool]:
    """Start the program the system's own list has under this name: True
    started, False listed but would not start, None not in the list (or no
    list could be read)."""
    app = installed_apps.find(app_name)
    if app is None:
        return None
    print(f"[open_app] {app_name!r} is {app.name!r} in the system's list")
    return installed_apps.launch(app)


def _last_resort(app_name: str) -> bool:
    """The desktop's search box - ONLY when the system's list of programs
    could not be read at all. With a list, a name it does not have is not a
    program here, and the search box would turn it into a web search
    (beta 2026-10-13: Enter opened the browser on "calculatorapp.exe")."""
    if installed_apps.catalog():
        return False
    return _desktop_search(app_name)


def _desktop_search(app_name: str) -> bool:
    """Type the name into the desktop's own search and press Enter.

    The last resort, and the only one that reaches Store apps, shortcuts and
    anything else with no executable on PATH. It is also the one that cannot be
    verified from its own return value — which is fine, because nothing here is
    trusted on its own any more; the process table decides.
    """
    if not _PYAUTOGUI:
        return False
    try:
        if _SYSTEM == "Darwin":
            pyautogui.hotkey("command", "space")
        else:
            pyautogui.press("win")
        time.sleep(_SEARCH_SETTLE)
        # Characters, not US-layout key presses: pyautogui.write sends the key
        # a US keyboard would use, so on another layout "-", ":" and others
        # arrive as different characters. core/screenact types Unicode on
        # every platform, whatever the layout.
        from core import screenact
        typed = screenact.type_text(app_name)
        if not typed.ok:
            pyautogui.write(app_name, interval=0.05)
        time.sleep(_SEARCH_SETTLE)
        pyautogui.press("enter")
        return True
    except Exception as exc:
        print(f"[open_app] desktop search failed: {exc}")
        return False


def _launch_windows(app_name: str) -> bool:
    """-> was a launch REQUESTED successfully. Never 'did it open'.

    Three routes, none of them a shell:

      1. an executable on PATH, started as a one-element argument vector. The
         old code passed the raw string with shell=True, which is what let
         "notepad.exe & whoami" run two things.
      2. a URI scheme such as `ms-settings:` — handed to the OS handler with
         os.startfile, which is what the shell would have called anyway,
         without a command line for anything to be appended to.
      3. the Start Menu, typed like a person would.
    """
    resolved = shutil.which(app_name)
    if resolved:
        try:
            subprocess.Popen(
                [resolved],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
        except Exception as exc:
            print(f"[open_app] Popen failed for {resolved!r}: {exc}")

    # A scheme, not a path: "ms-settings:", "spotify:", "steam://run/...".
    # Checked before ":" appears anywhere else — a Windows path has one too,
    # at index 1, and that is a file, not a scheme.
    # A scheme is a letter, then letters, digits, "+", "-" or "." (RFC 3986).
    # The old test (isalnum) refused "ms-settings:" for its hyphen, so "open
    # Settings" typed the address into the Start search instead - where it
    # arrived as "sm-settings" (beta 2026-10-12).
    scheme, _, rest = app_name.partition(":")
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9+.\-]+", scheme or "") and (rest or app_name.endswith(":")):
        try:
            os.startfile(app_name)               # noqa: S606 — no shell involved
            return True
        except Exception as exc:
            print(f"[open_app] startfile failed for {app_name!r}: {exc}")

    listed = _from_catalog(app_name)
    if listed is not None:
        return listed
    return _last_resort(app_name)


def _launch_macos(app_name: str) -> bool:
    for candidate in (app_name, f"{app_name}.app"):
        try:
            result = subprocess.run(
                ["open", "-a", candidate], capture_output=True, timeout=8
            )
            if result.returncode == 0:
                return True
        except Exception:
            pass

    binary = shutil.which(app_name) or shutil.which(app_name.lower())
    if binary:
        try:
            subprocess.Popen(
                [binary], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
            return True
        except Exception:
            pass

    listed = _from_catalog(app_name)
    if listed is not None:
        return listed
    return _last_resort(app_name)


_LINUX_TERMINALS = [
    "x-terminal-emulator", "gnome-terminal", "konsole", "xfce4-terminal",
    "xterm", "lxterminal", "mate-terminal", "tilix", "alacritty", "kitty",
]


def _launch_linux(app_name: str) -> bool:
    # "terminal" means whichever one this distribution actually ships.
    if app_name in ("x-terminal-emulator", "gnome-terminal", "terminal"):
        for term in _LINUX_TERMINALS:
            path = shutil.which(term)
            if not path:
                continue
            try:
                subprocess.Popen(
                    [path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
                )
                return True
            except Exception:
                continue

    binary = (
        shutil.which(app_name)
        or shutil.which(app_name.lower())
        or shutil.which(app_name.lower().replace(" ", "-"))
        or shutil.which(app_name.lower().replace(" ", "_"))
    )
    if binary:
        try:
            subprocess.Popen(
                [binary], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
            return True
        except Exception:
            pass

    for name in (
        app_name.lower(),
        app_name.lower().replace(" ", "-"),
        app_name.lower().replace(" ", ""),
    ):
        try:
            result = subprocess.run(
                ["gtk-launch", name], capture_output=True, timeout=5
            )
            if result.returncode == 0:
                return True
        except FileNotFoundError:
            break
        except Exception:
            pass

    try:
        result = subprocess.run(
            ["xdg-open", app_name], capture_output=True, timeout=5
        )
        if result.returncode == 0:
            return True
    except Exception:
        pass

    listed = _from_catalog(app_name)
    if listed is not None:
        return listed
    return _last_resort(app_name)


_LAUNCHERS = {
    "Windows": _launch_windows,
    "Darwin": _launch_macos,
    "Linux": _launch_linux,
}


# ─────────────────────────────────────────────────────────────────────────────
#  HUD helpers — no-ops without a player, exactly as the whatsapp plugins do
# ─────────────────────────────────────────────────────────────────────────────
def _log(player, message: str) -> None:
    if player:
        try:
            player.write_log(message)
        except Exception:
            pass


def _say(player, instruction: str) -> None:
    if player and hasattr(player, "request_say"):
        try:
            player.request_say(instruction)
        except Exception:
            pass


# ─────────────────────────────────────────────────────────────────────────────
#  Launch + verify, off the conversation's thread
# ─────────────────────────────────────────────────────────────────────────────
def _launch_and_verify(player, spoken: str, launcher_name: str,
                       before: set[int]) -> None:
    """The part that takes seconds. Speaks ONLY when something needs saying.

    Silence means it worked: the window is on the user's screen and a second
    announcement over the top of it is noise — the same reasoning
    whatsapp_call.py applies to a phone that is already ringing.
    """
    try:
        launcher = _LAUNCHERS[_SYSTEM]
        requested = launcher(launcher_name)
        if not requested and launcher_name.lower() != spoken.lower():
            requested = launcher(spoken)

        appeared = appidentity.wait_for_launch(
            spoken, before, timeout=_LAUNCH_TIMEOUT
        )
        if appeared is not None:
            _log(player, f"{get_assistant_name()}: {appeared.label} est ouvert.")
            return

        if not requested:
            trouble = (f"{spoken} n'a pas pu être démarré — rien sur ce système "
                       f"ne répond à ce nom, il n'est donc peut-être pas installé")
        else:
            trouble = (f"Le démarrage de {spoken} a été demandé, mais aucune nouvelle application "
                       f"n'est apparue en {int(_LAUNCH_TIMEOUT)} secondes, son ouverture "
                       f"n'est donc PAS confirmée — il est peut-être lent à charger, ou pas "
                       f"installé sous ce nom")

        _log(player, f"{get_assistant_name()}: {trouble}")
        _say(player, "Dis à l'utilisateur, en une phrase courte dans sa propre "
                     f"langue : {trouble}")
    except Exception as exc:
        print(f"[open_app] {type(exc).__name__}: {exc}")
        _say(player, "Dis à l'utilisateur, en une phrase courte dans sa propre "
                     f"langue : l'ouverture de {spoken} a échoué — {exc}")


# ─────────────────────────────────────────────────────────────────────────────
#  Entry point
# ─────────────────────────────────────────────────────────────────────────────
def open_app(parameters=None, response=None, player=None,
             session_memory=None) -> str:
    spoken = ((parameters or {}).get("app_name") or "").strip()
    if not spoken:
        return outcome.failed("open_app", "aucun nom d'application n'a été donné")

    if _SYSTEM not in _LAUNCHERS:
        return outcome.failed(
            "open_app", f"ce système d'exploitation ({_SYSTEM}) n'est pas pris en charge",
            app=spoken,
        )

    # Already open? Then there is nothing to launch and nothing to wait for,
    # and saying so is more useful than a second copy. This is also the one
    # branch that can answer `done` immediately, because the evidence is
    # already in hand rather than somewhere in the next ten seconds.
    #
    # include_self, unlike the close path, and for the opposite reason. There
    # the assistant's own processes must never be a TARGET; here the question
    # is only "is this already running", and it is already running whether the
    # process belongs to us or not. Without this, asking to open the very
    # application the assistant lives inside reports `started` and goes off to
    # launch a second copy of it — seen exactly that way, against a packaged
    # build whose siblings the close guard had just learnt to protect.
    if not _startable(appidentity.launcher_name(spoken)) and not _startable(spoken):
        # No spelling of it is installed: the name may be in another language
        # than the system's, or a description. The system's own list decides,
        # before anything is looked for or started under the wrong name.
        meant = installed_apps.find_by_meaning(spoken)
        if meant is not None:
            print(f"[open_app] {spoken!r} means {meant.name!r} on this system")
            spoken = meant.name
    listed = installed_apps.find(spoken)
    if listed is not None and _SYSTEM == "Windows":
        # Its window on the taskbar, minimised or behind others, by the name
        # the system shows for it: a store app's window belongs to the frame
        # host, not to its own process, so raising the process missed a
        # minimised Settings (2026-10-13). Checked: done only when in front.
        try:
            from core import screenact
            raised = screenact._from_taskbar(listed.name)
        except Exception:
            raised = None
        if raised is not None and raised.ok:
            _log(player, f"{get_assistant_name()}: {listed.name} ramené au premier plan.")
            return _then_screen_agent(outcome.done(
                "open_app", app=spoken, matched=listed.name,
                already_running=True, focused=True, verified=True))
    existing = appidentity.running(spoken, include_self=True)
    if existing and listed is not None:
        # The system lists a program by this name, so "already running" means
        # THAT program's process - not any window whose title has the words in
        # it. Measured: "system settings" found a browser tab titled "system
        # settings - Search" and brought the browser forward.
        variants = appidentity.spelling_variants(spoken)
        existing = [m for m in existing
                    if any(appidentity._score(q, m.name, []) > 0 for q in variants)]
    if existing:
        best = existing[0]
        # ALREADY RUNNING IS NOT ALREADY DONE.
        #
        # This branch used to report "it was already open" and stop. That is
        # true and useless: an application running behind three other windows
        # is not on the user's screen, nothing changed when they asked, and
        # from where they are sitting the assistant did not open anything.
        # Reported as a bug in exactly those words — "it does not even open
        # applications" — with WhatsApp and Edge both running in the tray.
        #
        # Clicking a taskbar icon for a running app raises its window. So does
        # this. When there is no window to raise — a background service, or an
        # app that has gone to the tray — focus() says so and the launcher runs
        # below, which is what brings a tray app back.
        # Try every candidate, not just the best-scoring one.
        #
        # A modern application is many processes and only one of them owns the
        # window. Ranking puts the exact name match first, and on Windows that
        # is routinely a background service: measured here, `WhatsApp` and
        # `msedge` both scored 100 on processes with no window at all, so
        # focusing "the best match" focused nothing and the branch gave up.
        #
        # Store apps are the harder half of the same thing — their window
        # belongs to ApplicationFrameHost, not to the app's own process — which
        # is why failing all of these falls through to the launcher rather than
        # reporting failure. Typing the name into the Start Menu raises a
        # running Store app, and that is the path that ends up serving them.
        for candidate in existing[:8]:
            if appidentity.focus(candidate):
                _log(player, f"{get_assistant_name()}: {candidate.label} ramené au premier plan.")
                return _then_screen_agent(outcome.done(
                    "open_app", app=spoken, matched=candidate.label,
                    already_running=True, focused=True, verified=True,
                ))
        print(f"[open_app] {best.label} is running but no window could be "
              f"raised — launching it instead, which is what brings back an "
              f"app that is only in the tray.")

    launcher_name = appidentity.launcher_name(spoken)
    if not _startable(launcher_name) and not _startable(spoken):
        # Said now, not twelve seconds later: the caller (a person, or the
        # screen agent deciding its next step) can choose a listed program
        # or another way at once.
        near = installed_apps.closest(spoken)
        return outcome.failed(
            "open_app", f"aucun programme appelé {spoken!r} n'est installé ici"
            + (f" ; les noms les plus proches que le système liste : {', '.join(near)}" if near else "")
            # Measured: asked for "Not Defteri" (Notepad's Turkish name) on an
            # English Windows, the model opened OneNote from this list and
            # said it had opened Notepad (2026-10-14).
            + ". N'ouvre jamais un autre programme à la place. Si l'utilisateur l'a nommé dans "
              "sa propre langue, réessaie une fois avec le nom que le programme porte "
              "sur ce système (généralement son nom anglais) ; sinon, dis-le à l'utilisateur",
            app=spoken)
    before = appidentity.snapshot()
    _log(player, f"{get_assistant_name()}: Ouverture de {spoken}…")

    threading.Thread(
        target=_launch_and_verify,
        args=(player, spoken, launcher_name, before),
        daemon=True, name=f"open-app-{spoken[:20]}",
    ).start()

    # Facts, not a sentence. Handing the model a finished English sentence is
    # an invitation to repeat it verbatim — whatsapp_call.py has the receipt:
    # a request made in Turkish came back in English, padded with an offer
    # nobody had made. The model writes the sentence, in the user's language.
    return _then_screen_agent(outcome.started("open_app", app=spoken))


def _startable(name: str) -> bool:
    """Can this name be started at all: on the PATH, a URI scheme, in the
    system's list of programs - or no list could be read (then the desktop's
    search is tried, as before)."""
    if not name:
        return False
    if shutil.which(name):
        return True
    scheme, _, rest = name.partition(":")
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9+.\-]+", scheme or "") and (rest or name.endswith(":")):
        return True
    if _SYSTEM == "Linux" and name in ("x-terminal-emulator", "gnome-terminal", "terminal"):
        return True
    if _SYSTEM == "Darwin":
        return True                    # `open -a` knows names the folders do not show
    return not installed_apps.catalog() or installed_apps.find(name) is not None


def _then_screen_agent(result: str) -> str:
    """In the product, what comes after an open. "Open Blender and add a
    cylinder" went here, Blender opened, and the turn ended with nothing added
    (beta 2026-10-12); the work inside a program is the screen agent's."""
    try:
        from core import edition
        if not edition.is_product():
            return result
    except Exception:
        return result
    return (f"{result} -- Si l'utilisateur a seulement demandé de l'ouvrir, dis qu'il est en train de s'ouvrir. S'il a "
            f"demandé QUOI QUE CE SOIT d'autre dedans (ajouter, créer, modifier, trouver, montrer comment...), appelle "
            f"screen_agent MAINTENANT, dans ce même tour, avec la tâche entière : il attend le "
            f"programme, regarde l'écran et continue jusqu'à ce que la tâche soit terminée.")


# ── Tool declaration (auto-discovered by core/action_loader.py) ──────────────
TOOL = {
    "name": "open_app",
    # The long description carries the launch-reporting protocol as well;
    # that rule now lives once in prompt.txt [EXECUTION], so this keeps only
    # what decides BETWEEN tools — which is the browser trap, measured to
    # produce a second Chrome profile and a "Who's using Chrome?" picker.
    "brief": ("Ouvre une application sur cet ordinateur — l'application elle-même, rien "
              "à l'intérieur. Une page web ou quoi que ce soit dans le navigateur relève de browser_control "
              "seul ; ouvrir d'abord le navigateur ici le lance deux fois. Pour FERMER "
              "une application, utilise computer_control avec action='close_app'."),
    "description": (
        "Ouvre une application sur cet ordinateur — et uniquement cela. Utilise-le quand "
        "l'utilisateur veut qu'un programme soit ouvert, sans rien de plus. Quand il veut aussi "
        "que quelque chose soit FAIT dedans après l'ouverture (ajouter un cube dans Blender, créer une "
        "playlist, changer un réglage, lui montrer comment faire quelque chose là-dedans), ce "
        "n'est PAS cet outil : appelle screen_agent une fois avec la demande entière — il "
        "ouvre le programme lui-même puis fait le reste en regardant "
        "l'écran. Mets le nom de l'application dans 'app_name' exactement comme l'utilisateur "
        "l'a dit. "
        "Cet outil répond immédiatement et confirme le lancement en "
        "arrière-plan : avec status=started, dis seulement qu'elle est en train de s'ouvrir, jamais qu'elle "
        "est ouverte. Si elle n'apparaît pas, on te le dira séparément — "
        "transmets-le simplement au lieu d'affirmer un succès. Ne dis jamais que tu as ouvert "
        "quelque chose sans appeler cet outil. "
        "Pour FERMER une application, utilise computer_control avec action='close_app', "
        "pas cet outil. "
        "N'utilise PAS cet outil pour atteindre une PAGE WEB. « ouvre Chrome et va sur "
        "YouTube », « ouvre YouTube », « cherche sur le web » relèvent tous de browser_control "
        "seul — il ouvre le navigateur lui-même. Appeler d'abord open_app pour le navigateur "
        "puis browser_control lance le navigateur DEUX FOIS, la "
        "seconde copie sur un autre profil, ce qui affiche un sélecteur « Qui utilise "
        "Chrome ? » à l'écran. Utilise cet outil uniquement quand l'utilisateur veut "
        "l'application et rien dedans."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "app_name": {
                "type": "STRING",
                "description": (
                    "Le VRAI nom de l'application, pas l'abréviation de l'utilisateur. "
                    "Développe les abréviations et surnoms avant de les passer : "
                    "« wp » ou « whats » donne 'WhatsApp', « ig » donne 'Instagram', « vs "
                    "code » donne 'Visual Studio Code'. Un fragment de deux lettres "
                    "correspond au mauvais programme — « wp » trouve WPS Office. Un nom "
                    "dit dans la langue de l'utilisateur correspond au nom propre du programme sur "
                    "ce système — généralement son nom anglais — pas à une traduction "
                    "de celui-ci. N'importe quelle application de la machine convient ; il n'y a pas de "
                    "liste fixe."
                ),
            }
        },
        "required": ["app_name"],
    },
    "handler": open_app,
}
