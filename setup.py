"""
MARK LIV — one-time setup.

Installs the Python dependencies for THIS operating system only: the OS-specific
packages in requirements.txt carry `sys_platform` markers, so a macOS or Linux
user never pulls Windows-only libraries (and vice-versa). Then it fetches the
Playwright browsers needed for web automation (current-OS builds only).

Two things it deliberately does NOT install:
  * the optional local wake word ("Hey Jarvis") — one-click, opt-in, from
    ⚙ → WAKE WORD inside the app;
  * anything for the avatar — the holographic head renders in software on the
    PyQt6 and numpy already listed here. No GPU, no OpenGL, no extra packages.
"""
import platform
import subprocess
import sys
from pathlib import Path

OS = platform.system()  # "Windows" | "Darwin" | "Linux"
HERE = Path(__file__).resolve().parent

MIN_PY = (3, 11)        # hard floor: below this the syntax used here won't parse
MAX_PY = (3, 13)        # highest version this is actually tested on


def _run(label: str, args: list[str]) -> None:
    print(f"\n▶ {label}")
    subprocess.run(args, check=True)


def _check_python() -> None:
    """Fail immediately and clearly rather than deep inside a pip resolver.

    A wrong interpreter is the single most common way this install goes sideways,
    and the error it produces on its own names a wheel, not the real problem.
    """
    v = sys.version_info[:2]
    if v > MAX_PY:
        # Newer is a warning, not a wall. Turning away someone who installed
        # today's Python is a worse first impression than a version that
        # turns out to work fine, and if a wheel really is missing pip says
        # so plainly.
        print(f"\n⚠️  Python {v[0]}.{v[1]} est plus récent que la version "
              f"{MAX_PY[0]}.{MAX_PY[1]} sur laquelle ce programme a été "
              f"testé. Poursuite de l’installation — si un paquet n’a pas "
              f"encore de wheel, installez Python {MAX_PY[0]}.{MAX_PY[1]} "
              f"et relancez l’installation avec cette version.")
        return
    if v < MIN_PY:
        print(f"\n❌ Python {v[0]}.{v[1]} détecté — MARK LIV nécessite au "
              f"moins Python {MIN_PY[0]}.{MIN_PY[1]}.")
        print("   Installez une version prise en charge et relancez "
              "l’installation avec celle-ci, par ex. :")
        print(f"     py -{MIN_PY[0]}.{MIN_PY[1]} setup.py        (Windows)")
        print(f"     python{MIN_PY[0]}.{MIN_PY[1]} setup.py      (macOS / Linux)")
        sys.exit(1)


def _check_assets() -> None:
    """The avatar's face is a shipped file; a truncated clone should say so."""
    face = HERE / "core" / "face_model.obj"
    if not face.exists() or face.stat().st_size < 4096:
        print(
            "\n⚠️  core/face_model.obj est manquant ou tronqué — l’avatar "
            "utilisera par défaut le noyau lumineux simple.\n"
            "    Reclonez le dépôt, ou retéléchargez ce seul fichier."
        )


def main() -> None:
    print(f"⚙  Installation de MARK LIV — système d’exploitation détecté : "
          f"{OS or 'inconnu'}, Python {sys.version_info[0]}.{sys.version_info[1]}")
    _check_python()

    # requirements.txt filters OS-specific extras by itself via pip markers.
    _run("Installation des dépendances Python (composants propres au système "
         "d’exploitation filtrés automatiquement)…",
         [sys.executable, "-m", "pip", "install", "-r", "requirements.txt"])

    # Chromium covers Chrome/Edge/Opera/Brave/Vivaldi; Firefox for Firefox.
    # (Safari automation additionally needs: python -m playwright install webkit)
    # Not fatal: these are a few hundred megabytes from a CDN that a corporate
    # network or a flaky connection can refuse, and everything except browser
    # automation works without them. Failing the whole install there would send
    # a user away from a working app.
    try:
        _run("Installation des navigateurs Playwright (chromium + firefox)…",
             [sys.executable, "-m", "playwright", "install", "chromium", "firefox"])
    except (subprocess.CalledProcessError, FileNotFoundError) as e:
        print(f"\n⚠️  Les navigateurs Playwright n’ont pas été installés ({e}).")
        print("    Tout fonctionne, sauf l’automatisation du navigateur. "
              "Réessayez plus tard avec :")
        print(f'    {sys.executable} -m playwright install chromium firefox')

    _check_assets()

    # ── OS-specific post-install notes ────────────────────────────────────────
    if OS == "Windows":
        try:
            import win32com.client  # noqa: F401
        except ImportError:
            postinstall = Path(sys.executable).parent / "Scripts" / "pywin32_postinstall.py"
            print(
                "\n⚠️  pywin32 ne s’est pas enregistré correctement — la "
                "création du raccourci sur le bureau utilisera une solution "
                "de repli plus lente. Pour corriger cela, exécutez :\n"
                f'    "{sys.executable}" -m pip install --force-reinstall pywin32\n'
                f'    "{sys.executable}" "{postinstall}" -install'
            )
    elif OS == "Linux":
        print(
            "\nℹ️  Note Linux — certaines actions système commandées à la "
            "voix font appel à des outils natifs. Installez ceux que vous "
            "utiliserez via votre gestionnaire de paquets :\n"
            "    • volume      → pulseaudio-utils   (pactl)\n"
            "    • luminosité  → brightnessctl\n"
            "    • rappels     → systemd (systemd-run) ou 'at'\n"
            "    • ouvrir URL  → xdg-utils          (xdg-open)"
        )
    elif OS == "Darwin":
        print(
            "\nℹ️  Note macOS — le volume, la luminosité et les rappels "
            "utilisent 'osascript' / LaunchAgents, intégrés au système, "
            "aucun outil supplémentaire n’est donc requis.\n"
            "    Pour l’automatisation de Safari uniquement : "
            "python -m playwright install webkit"
        )

    print("\n✅ Installation terminée !")
    print("   1) Lancez-le :  python main.py")
    print("   2) Collez votre clé API Gemini gratuite lorsque l’écran "
          "d’installation s’affichera.")
    print("   3) (Facultatif) Activez « Hey Jarvis » depuis ⚙ → WAKE WORD.")


if __name__ == "__main__":
    main()
