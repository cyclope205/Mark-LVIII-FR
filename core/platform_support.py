"""
core/platform_support.py — what this particular machine can actually let the
assistant do, and what it cannot.

WHY THIS EXISTS
    "It doesn't work properly on Linux" and "it's bad on macOS" were reported
    for a long time without anybody being able to say WHICH part failed. The
    answer turns out to be the same in both cases, and it is not a bug in any
    one file: on some systems the operating system refuses to let any program
    drive the keyboard, the mouse or the screen, and everything built on top of
    that then fails silently.

    LINUX / WAYLAND
        Wayland is the default session on Ubuntu 22.04 and later, on Fedora,
        and on current GNOME and KDE. It has no equivalent of X11's "any client
        may synthesise input anywhere" — that was the security hole it was
        designed to close. So `pyautogui` cannot type or click, `mss` cannot
        capture the screen, and `xdotool` and `wmctrl` do nothing. None of them
        raises: they return success and have no effect, which is the worst
        possible failure and precisely why this reads as "the assistant is
        broken" rather than "the platform does not permit this".

    macOS / PERMISSIONS
        Driving the keyboard needs Accessibility, and capturing the screen
        needs Screen Recording. Both are off until the user grants them in
        System Settings, and until then the same APIs return success and do
        nothing.

WHAT THIS MODULE DOES ABOUT IT
    It does not fix any of that — none of it is fixable from inside the app.
    It makes it VISIBLE: the limits are reported to the user in the activity
    log, and, more importantly, to the MODEL through `_describe_limits`, so the
    assistant says "I can't drive the screen in this session, because Wayland
    does not allow it" instead of cheerfully reporting a click that never
    happened.

    That is the same rule the rest of this release follows: never claim an
    outcome that was not observed. A platform that forbids the action is just
    another thing that was not observed.
"""
from __future__ import annotations

import os
import platform
import shutil
import sys
from dataclasses import dataclass, field


@dataclass
class Support:
    """What is possible here. Every field is a fact about THIS machine."""

    os_name: str
    can_control_input: bool = True      # type, click, hotkeys
    can_capture_screen: bool = True     # screenshots, vision
    can_focus_windows: bool = True      # raise another app's window
    notes: list[str] = field(default_factory=list)

    @property
    def fully_capable(self) -> bool:
        return (self.can_control_input and self.can_capture_screen
                and self.can_focus_windows)


def _linux_session() -> str:
    """'wayland', 'x11', or '' when there is no graphical session at all."""
    session = (os.environ.get("XDG_SESSION_TYPE") or "").strip().lower()
    if session in ("wayland", "x11"):
        return session
    # XDG_SESSION_TYPE is not always set — a compositor's own variable is the
    # reliable second opinion, and DISPLAY is the last one.
    if os.environ.get("WAYLAND_DISPLAY"):
        return "wayland"
    if os.environ.get("DISPLAY"):
        return "x11"
    return ""


def detect() -> Support:
    """Work out what this machine permits. Never raises, never blocks.

    Deliberately cheap — environment variables and `shutil.which` — because it
    runs at startup and because the expensive way to find out is to try the
    action and watch it silently do nothing, which is the problem.
    """
    system = platform.system()

    if system == "Windows":
        return Support(os_name="Windows")

    if system == "Darwin":
        support = Support(os_name="macOS")
        # There is no reliable way to READ the Accessibility permission without
        # a native extension, so this cannot be a hard answer — it is a warning
        # attached to the thing people actually get wrong.
        support.notes.append(
            "macOS demande deux autorisations avant qu’un assistant puisse piloter l’"
            "ordinateur : Accessibilité (pour taper et cliquer) et Enregistrement de l’écran "
            "(pour voir l’écran), toutes deux dans Réglages Système > Confidentialité et "
            "sécurité. Tant qu’elles ne sont pas accordées, ces actions semblent réussir "
            "et ne font rien."
        )
        return support

    # ── Linux ────────────────────────────────────────────────────────────────
    session = _linux_session()
    support = Support(os_name="Linux")

    if not session:
        support.can_control_input = False
        support.can_capture_screen = False
        support.can_focus_windows = False
        support.notes.append(
            "Aucune session graphique n’a été trouvée, donc rien sur cette machine ne peut être "
            "tapé, cliqué, capturé ni mis au premier plan. La voix, la mémoire, les fichiers et le "
            "Web fonctionnent toujours."
        )
        return support

    if session == "wayland":
        # The whole point of Wayland is that one client cannot drive another.
        # XWayland covers apps that ask for X11, but synthetic input into
        # native Wayland windows is not available to us at all.
        support.can_control_input = False
        support.can_capture_screen = False
        support.can_focus_windows = False
        support.notes.append(
            "C’est une session Wayland, qui ne laisse pas un programme taper, "
            "cliquer, capturer l’écran ni mettre la fenêtre d’un autre programme au premier plan — par "
            "conception, pas par défaut. L’ouverture d’applications, les fichiers, le Web, "
            "la mémoire et toute la chaîne vocale ne sont pas affectés. Se déconnecter "
            "et choisir une session Xorg à l’écran de connexion rétablit le "
            "reste."
        )
        return support

    # X11: everything is possible, but two small tools carry window focus.
    if not (shutil.which("xdotool") or shutil.which("wmctrl")):
        support.can_focus_windows = False
        support.notes.append(
            "Ni xdotool ni wmctrl n’est installé, donc une application qui "
            "tourne déjà ne peut pas être mise au premier plan — elle sera "
            "relancée à la place. Installe l’un des deux pour corriger cela."
        )
    return support


def describe_for_model(support: Support) -> list[str]:
    """The limits, phrased for `_describe_limits` in main.py.

    Written as facts about the machine rather than as refusals, because a model
    told "you cannot do X here, and this is why" explains it to the user; a
    model told "do not do X" invents a reason.
    """
    lines: list[str] = []
    if not support.can_control_input:
        lines.append(
            "- Tu NE PEUX PAS taper, cliquer, appuyer sur des touches ni déplacer la souris dans cette "
            "session : ce système d’exploitation ne permet pas à un programme d’en "
            "piloter un autre. N’essaie pas et ne prétends pas l’avoir fait "
            "— dis simplement que cette machine ne le permet pas.")
    if not support.can_capture_screen:
        lines.append(
            "- Tu NE PEUX PAS voir l’écran dans cette session, pour la même raison. "
            "Dis-le plutôt que de décrire quoi que ce soit.")
    if not support.can_focus_windows and support.can_control_input:
        lines.append(
            "- Tu ne peux pas mettre au premier plan une application déjà en cours d’exécution "
            "ici ; l’ouvrir démarre une autre fenêtre à la place.")
    return lines


def describe_for_user(support: Support) -> list[str]:
    """One line per note, for the activity log at startup."""
    return [f"SYS: {note}" for note in support.notes]


def _is_socket(path: str) -> bool:
    try:
        import stat
        return stat.S_ISSOCK(os.stat(path).st_mode)
    except OSError:
        return False


def choose_qt_audio_backend() -> str:
    """On Linux, point Qt Multimedia at the sound server this session really
    runs, before Qt picks one. Returns the backend set, "" when Qt's own
    choice is kept.

    Qt takes PipeWire whenever the PipeWire LIBRARY is installed — and many
    systems carry the library without running a PipeWire server (PulseAudio
    only, WSL, minimal desktops). There, Qt's PipeWire backend crashes the
    whole process (a segfault, nothing to catch) as soon as it lists the audio
    devices. So: a PipeWire server's socket is there → Qt's own choice; else a
    PulseAudio server → "pulseaudio"; else → "alsa". A QT_AUDIO_BACKEND the
    user set is never overridden.
    """
    if not sys.platform.startswith("linux") or os.environ.get("QT_AUDIO_BACKEND"):
        return ""
    run = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    remote = os.environ.get("PIPEWIRE_REMOTE") or "pipewire-0"
    if _is_socket(remote if os.path.isabs(remote) else os.path.join(run, remote)):
        return ""
    pulse = (os.environ.get("PULSE_SERVER") or "").strip()
    if pulse or _is_socket(os.path.join(run, "pulse", "native")):
        backend = "pulseaudio"
    else:
        backend = "alsa"
    os.environ["QT_AUDIO_BACKEND"] = backend
    return backend
