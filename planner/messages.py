"""Messagerie privée (Telegram). Une panne ici ne bloque jamais la tâche du jour."""
import json

from . import web


class Messages:
    def __init__(self, token, chat, http=web.request):
        self._token, self._chat, self._http = token, chat, http

    def __repr__(self):
        return "Messages(<masqué>)"

    def _call(self, method, payload):
        status, _, body = self._http("POST", f"https://api.telegram.org/bot{self._token}/{method}",
                                     {"Content-Type": "application/json"}, json.dumps(payload).encode(), 30)
        return status == 200 and bool(web.parse_json(body).get("ok"))

    def send(self, text):
        """True si le message est parti."""
        try:
            return self._call("sendMessage", {"chat_id": self._chat, "text": web.redact(text)[:4096],
                                              "link_preview_options": {"is_disabled": True}})
        except web.NetError:
            return False

    def reachable(self):
        """Vérifie le jeton et la conversation, sans envoyer de message."""
        try:
            return self._call("getChat", {"chat_id": self._chat})
        except web.NetError:
            return False
