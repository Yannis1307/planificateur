"""python -m planner run|check <compte>   (lancé par les workflows)

Le journal des passages est public : aucune exception ne doit afficher son message ici."""
import os
import sys

from . import check, web
from .api import Api
from .journal import log_crash, where
from .messages import Messages
from .repo import Repo
from .run import Publisher
from .vault import Vault


def main():
    mode, account_id = sys.argv[1:3]
    messages = Messages(os.environ.get("BOT_TOKEN", ""), os.environ.get("BOT_CHAT", ""))
    try:
        repo = Repo(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"], Vault(os.environ.get("DATA_KEY")))
        account = repo.read_settings(account_id)
        api = Api(account["instagram_id"], os.environ.get("API_TOKEN", "").strip(), allow_publish=mode == "run")
        if mode == "check":
            return check.check(account_id, account, repo, api, messages)
        if mode == "run":
            return Publisher(account_id, account, repo, api, messages).run()
        raise ValueError("commande inconnue")
    except BaseException as exc:  # y compris un arrêt forcé : jamais de trace Python dans le journal public
        log_crash(exc)
        messages.send(f"❌ Planificateur ({account_id}) : erreur inattendue. {where(exc)}\n{web.redact(exc)[:500]}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
