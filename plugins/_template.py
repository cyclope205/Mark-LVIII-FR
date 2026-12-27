"""
Modèle de plugin JARVIS prêt à l'emploi.

Copie ce fichier, renomme-le (sans tiret bas au début), remplis PLUGIN et run().
Aucun autre fichier n'a besoin de changer — JARVIS le découvre automatiquement
au démarrage.

UNE RÈGLE SI TON PLUGIN DOIT DEMANDER QUELQUE CHOSE À UN MODÈLE
    Passe par `core.gemini`. Ne construis jamais ton propre `genai.Client`.

        from core import gemini
        answer = gemini.text(prompt, tier=gemini.FAST)          # décisions courtes
        answer = gemini.text(prompt, tier=gemini.SMART,         # raisonnement, code
                             timeout_ms=60_000)
        data   = gemini.as_json(prompt, tier=gemini.SMART)      # réponse structurée
        resp   = gemini.call(contents, tier=gemini.SMART)       # l'objet complet

    Tu obtiens trois choses impossibles à ajouter après coup : une échéance sur
    chaque appel, une échelle qui passe à un autre modèle quand l'un est à court
    de quota ou ne répond pas, et — depuis Mark LVI — le fournisseur que
    l'utilisateur a configuré dans ⚙ → MOTEUR & FOURNISSEURS, pour que ton
    plugin continue de fonctionner sur Ollama ou une autre API quand le quota
    texte de Gemini est épuisé.

    Un client codé en dur n'obtient rien de tout cela et reste bloqué pour
    toujours quand son seul modèle va mal, ce qui est exactement le défaut que
    l'échelle a été construite pour éliminer.
"""

PLUGIN = {
    "name": "my_plugin",                     # snake_case, unique, ^[a-zA-Z_][a-zA-Z0-9_]{0,63}$
    "description": (
        "Une ou deux phrases que Gemini utilise pour décider quand appeler cet "
        "outil. Sois explicite sur les phrases déclencheuses et, s'il peut être "
        "confondu avec un autre outil, dis quel outil ne PAS utiliser à la place "
        "(voir la description de game_updater dans main.py pour le modèle)."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "example_arg": {"type": "STRING", "description": "Ce que signifie cet argument"},
        },
        "required": [],   # omettre ou laisser vide pour un outil sans argument
    },
}

def run(parameters: dict, player=None, session_memory=None) -> str:
    """
    parameters : dict des arguments extraits par Gemini, correspondant à
                 PLUGIN['parameters'].
    player : l'instance JarvisUI — utilise player.write_log(f"JARVIS: ...") pour
             journaliser, comme actions/*.py. Peut être None.
    session_memory : réservé, généralement None aujourd'hui (les outils de base
                     passent aussi None pour la plupart).
    Renvoie une courte chaîne en langage naturel — elle est prononcée à
    l'utilisateur. Ne lève jamais d'exception : attrape tes propres erreurs et
    renvoie plutôt une chaîne d'erreur prononcée (le chargeur attrape aussi les
    exceptions comme second filet de sécurité, mais ne compte pas dessus).
    """
    example_arg = parameters.get("example_arg", "")
    try:
        result_text = f"C'est fait avec {example_arg}."
    except Exception as e:
        return f"Monsieur, my_plugin a échoué : {e}"
    if player:
        try:
            player.write_log(f"JARVIS: {result_text}")
        except Exception:
            pass
    return result_text
