"""Requêtes HTTP (bibliothèque standard), et masquage des secrets dans tout ce qui est écrit."""
import http.client
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

SECRET_ENV = ("API_TOKEN", "BOT_TOKEN", "BOT_CHAT", "DATA_KEY", "GITHUB_TOKEN")
SECRET_RE = re.compile(r"https://[\w.-]*githubusercontent\.com/\S+|\bEA[A-Za-z0-9]{40,}|\d{5,}:[A-Za-z0-9_-]{30,}|gh[a-z]_[A-Za-z0-9]{20,}")
USER_AGENT = "planificateur/1.0"


class NetError(Exception):
    """Pas de réponse (coupure, délai dépassé). La requête est PEUT-ÊTRE arrivée quand même."""


def redact(text):
    """Retire les jetons d'un texte avant de l'envoyer ou de l'enregistrer."""
    text = str(text)
    for key in SECRET_ENV:
        value = os.environ.get(key, "")
        if len(value) >= 6:
            text = text.replace(value, "<secret>")
    return SECRET_RE.sub("<secret>", text)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # jamais de redirection automatique : l'en-tête Authorization partirait vers un autre site


_opener = urllib.request.build_opener(_NoRedirect)


def request(method, url, headers=None, data=None, timeout=60, save_to=None):
    """Renvoie (code HTTP, en-têtes, corps). data : octets, ou fichier ouvert (avec Content-Length dans headers).
    Un code 4xx/5xx n'est pas une exception. Pas de réponse du tout : NetError (sans l'adresse dans le message)."""
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"User-Agent": USER_AGENT, **(headers or {})})
    try:
        try:
            response = _opener.open(req, timeout=timeout)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            if save_to is not None and response.status == 200:
                with open(save_to, "wb") as out:
                    while chunk := response.read(1 << 20):
                        out.write(chunk)
                return response.status, dict(response.headers), b""
            return response.status, dict(response.headers), response.read()
    except (OSError, http.client.HTTPException) as exc:  # URLError et TimeoutError sont des OSError
        reason = getattr(exc, "reason", None)
        kind = type(reason).__name__ if isinstance(reason, Exception) else type(exc).__name__
        raise NetError(f"pas de réponse de {urllib.parse.urlsplit(url).hostname} ({kind})") from None


def parse_json(body):
    try:
        return json.loads(body)
    except ValueError:
        return {}
