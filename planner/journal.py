"""Journal PUBLIC. Seulement les phrases fixes ci-dessous : jamais une donnée, un nom, un lien ou une réponse d'API.
Les détails partent dans la messagerie privée et dans l'état chiffré."""
import traceback
from pathlib import Path

MESSAGES = {
    # Fins normales
    "too_early": "Fin : pas encore la date de début.",
    "done_today": "Fin : déjà fait aujourd'hui.",
    "out_of_hours": "Fin : hors de la plage horaire.",
    "blocked": "Fin : arrêt demandé jusqu'à demain.",
    "nothing_left": "Fin : plus rien en attente.",
    "nothing_today": "Fin : rien de prévu aujourd'hui.",
    "still_processing": "Fin : préparation pas terminée, le passage suivant prendra le relais.",
    "ready_later": "Fin : prêt, le passage suivant prendra le relais.",
    "changed": "Fin : le contenu vient de changer, le passage suivant prendra le relais.",
    # Étapes
    "file_sent": "Fichier envoyé.",
    "link_open": "Lien temporaire prêt.",
    "link_read": "Fichier lu par le lien.",
    "link_deleted": "Fichier temporaire effacé.",
    "link_left": "Fichier temporaire pas effacé, nouvel essai au prochain passage.",
    "link_dead": "Le lien temporaire ne répond plus.",
    "link_alive": "Le lien temporaire répond encore.",
    "direct": "Le lien n'a pas marché, envoi direct.",
    "retry": "Nouvel essai.",
    "ready": "Préparation terminée.",
    "waiting": "Attente de l'heure prévue...",
    "attempt_saved": "Tentative enregistrée.",
    "no_answer": "Pas de confirmation, vérification...",
    "previous_attempt": "Une tentative précédente est sans résultat, vérification...",
    "previous_not_done": "Elle n'avait pas abouti.",
    "done": "Fait.",
    "cleanup_later": "Ménage à refaire au prochain passage.",
    # Échecs
    "failed": "Échec. Détails envoyés en privé.",
    "failed_remote": "Échec : demande refusée. Détails envoyés en privé.",
    "failed_storage": "Échec : stockage. Détails envoyés en privé.",
    "failed_network": "Échec : réseau. Détails envoyés en privé.",
    "failed_save": "Échec : résultat pas enregistré.",
    # Vérification
    "check_account_ok": "[OK] bon compte",
    "check_account_bad": "[ÉCHEC] mauvais compte",
    "check_scopes_ok": "[OK] droits du jeton",
    "check_scopes_bad": "[ÉCHEC] droits du jeton incomplets",
    "check_token_forever": "[OK] le jeton n'expire pas",
    "check_token_expires": "[ATTENTION] le jeton a une date d'expiration (détails en privé)",
    "check_token_unknown": "[INFO] expiration du jeton non lisible",
    "check_file_missing": "[ÉCHEC] aucun fichier à tester",
    "check_file_ok": "[OK] fichier déchiffré et envoyé",
    "check_link_ok": "[OK] lien temporaire : FINISHED",
    "check_link_bad": "[ÉCHEC] lien temporaire refusé",
    "check_link_dead_ok": "[OK] le lien temporaire ne répond plus",
    "check_link_dead_bad": "[ÉCHEC] le lien temporaire répond encore",
    "check_state_IN_PROGRESS": "  statut : IN_PROGRESS",
    "check_state_FINISHED": "[OK] statut : FINISHED",
    "check_state_other": "[ÉCHEC] statut inattendu",
    "check_messages_ok": "[OK] messagerie joignable",
    "check_messages_bad": "[ÉCHEC] messagerie injoignable",
    "check_not_published": "Rien n'a été publié.",
    "check_success": "VÉRIFICATION RÉUSSIE",
    "check_failure": "VÉRIFICATION RATÉE",
}


def log(key):
    print(MESSAGES[key], flush=True)


def where(exc):
    """« KeyError run.py:42 » : type d'erreur et lignes de NOTRE code, sans le message (il peut contenir des données)."""
    here = Path(__file__).parent
    frames = [f"{Path(f.filename).name}:{f.lineno}" for f in traceback.extract_tb(exc.__traceback__)
              if Path(f.filename).parent == here]
    return " ".join([type(exc).__name__] + frames[-4:])


def log_crash(exc):
    print(f"Erreur inattendue : {where(exc)}", flush=True)
