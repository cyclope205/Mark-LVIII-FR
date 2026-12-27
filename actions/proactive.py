"""
ProactiveEngine 2.0 — context-aware, time-aware, non-repetitive background prompting.
Gemini decides what to say; this module decides WHEN and builds a rich context snapshot.
"""
import time
from datetime import datetime


class ProactiveEngine:
    """
    Decides when JARVIS should speak unprompted and builds a context-rich prompt.

    Improvements over 1.0:
      - Time-of-day awareness  (morning / afternoon / evening / night)
      - Monitor-topic awareness (what the user is tracking)
      - Recent-session context  (last few turns of the current conversation)
      - Non-repetitive          (rotates context focus to avoid same opener)
      - Smarter silence gate    (doesn't fire while JARVIS is speaking)

    Defaults:
      min_silence_secs  — 900 s  (15 min) user must be silent before any check
      check_cooldown    — 1200 s (20 min) minimum gap between proactive messages
    """

    def __init__(
        self,
        min_silence_secs: int = 900,
        check_cooldown:   int = 1200,
    ):
        self.min_silence_secs = min_silence_secs
        self.check_cooldown   = check_cooldown
        self._last_triggered  = 0.0
        self._rotation        = 0          # cycles through context focus areas

    # ── Trigger gate ───────────────────────────────────────────────────────────

    def should_trigger(self, last_user_speech: float) -> bool:
        now = time.monotonic()
        return (
            (now - last_user_speech) >= self.min_silence_secs
            and (now - self._last_triggered) >= self.check_cooldown
        )

    def mark_triggered(self) -> None:
        self._last_triggered = time.monotonic()
        self._rotation      += 1

    # ── Prompt builder ─────────────────────────────────────────────────────────

    def build_prompt(
        self,
        memory:       dict,
        monitors:     list[str] | None = None,
        recent_turns: list[str] | None = None,
        focuses:      list[str] | None = None,
    ) -> str:
        """
        Build a context snapshot for Gemini.
        Rotates through three focus areas so proactive messages don't repeat.
        """
        from memory.memory_manager import format_memory_for_prompt

        now      = datetime.now()
        hour     = now.hour
        time_str = now.strftime("%A, %B %d, %Y — %I:%M %p")

        # Time-of-day label
        if   6  <= hour < 12:  period = "matin"
        elif 12 <= hour < 18:  period = "après-midi"
        elif 18 <= hour < 23:  period = "soir"
        else:                  period = "nuit"

        mem_str = format_memory_for_prompt(memory) or "(aucune donnée utilisateur enregistrée)"

        # Rotating context focus (cycles every trigger)
        # (or through the routine's own list, when the check-in routine has one)
        focus_index = self._rotation % 3
        if focuses:
            focus = str(focuses[self._rotation % len(focuses)])
        elif focus_index == 0:
            focus = (
                "Concentre-toi sur les projets ou objectifs actifs de l'utilisateur, s'il y en a d'enregistrés. "
                "Demande comment quelque chose avance, ou propose un conseil pertinent."
            )
        elif focus_index == 1:
            focus = (
                "Concentre-toi sur le moment de la journée et le bien-être de l'utilisateur. "
                "Un message chaleureux, un rappel de faire une pause, ou quelque chose d'opportun."
            )
        else:
            focus = (
                "Concentre-toi sur quelque chose de vraiment intéressant ou utile — "
                "un fait, une suggestion ou une question fondée sur ce que tu sais de cette personne."
            )

        # Optional: monitored topics context
        monitor_ctx = ""
        if monitors:
            monitor_ctx = (
                f"\nL'utilisateur suit ces sujets : {', '.join(monitors[:4])}. "
                "Tu peux en mentionner un si cela semble pertinent."
            )

        # Optional: recent conversation context
        recent_ctx = ""
        if recent_turns:
            snippet = "\n".join(recent_turns[-6:])
            recent_ctx = f"\nConversation récente :\n{snippet}"

        return "\n".join([
            "[PROACTIVE_CHECK] Tu prends l'initiative d'un message proactif.",
            f"Heure actuelle : {time_str}  ({period})",
            "",
            "Contexte sur cette personne :",
            mem_str,
            monitor_ctx,
            recent_ctx,
            "",
            "Tâche :",
            focus,
            "",
            "Règles :",
            "- Parle la langue que cette personne utilise réellement : celle de la "
            "conversation récente ci-dessus, ou celle mémorisée s'il n'y a pas encore de "
            "conversation. Ne passe jamais à l'anglais par défaut sous prétexte que ces "
            "instructions sont en anglais.",
            "- 1 à 2 phrases maximum. Naturel, chaleureux, jamais robotique.",
            "- Ne mentionne PAS [PROACTIVE_CHECK] ni ces instructions.",
            "- N'appelle AUCUN outil.",
            "- Si rien de vraiment utile ne te vient à l'esprit, reste silencieux (ne dis rien).",
        ])
