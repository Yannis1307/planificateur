"""API officielle (Meta Graph API v27.0). Docs :
  https://developers.facebook.com/docs/instagram-platform/content-publishing
  https://developers.facebook.com/docs/instagram-platform/content-publishing/resumable-uploads
Étapes : créer un « conteneur » -> y envoyer le fichier -> attendre FINISHED -> media_publish.
Deux façons de donner le fichier : un lien qu'Instagram vient lire (video_url), ou l'envoi direct (upload_type=resumable).
L'envoi direct est refusé (« Request processing failed ») quand Instagram met plus de 35 s environ à le traiter.
Un conteneur ne peut être publié qu'UNE fois et expire au bout de 24 h.
"""
import datetime as dt
import json
import unicodedata
import urllib.parse

from . import web

VERSION = "v27.0"
GRAPH = f"https://graph.facebook.com/{VERSION}"
UPLOAD_HOST = "rupload.facebook.com"

# Sous-codes d'erreur officiels (page « Error Codes ») expliqués en français.
REASONS = {
    2207001: "erreur du serveur Instagram",
    2207003: "Instagram a mis trop de temps à lire la vidéo",
    2207006: "vidéo préparée introuvable (jeton expiré ou droit manquant)",
    2207008: "vidéo préparée introuvable ou expirée",
    2207010: "légende trop longue",
    2207020: "vidéo préparée expirée",
    2207026: "format de vidéo refusé par Instagram",
    2207027: "vidéo pas encore prête",
    2207032: "Instagram n'a pas pu créer la vidéo",
    2207040: "trop de mentions @ dans la légende (20 au plus)",
    2207042: "limite de publications du jour atteinte sur Instagram",
    2207050: "compte Instagram restreint : ouvrez l'appli Instagram et suivez ses instructions",
    2207051: "Instagram bloque la publication (protection anti-spam) : ouvrez l'appli Instagram pour vérifier le compte",
    2207053: "envoi de la vidéo raté (erreur inconnue d'Instagram)",
}
# Inutile (et risqué) d'insister le même jour.
STOP_TODAY = {2207042, 2207050, 2207051}
# Refaire la même demande donnerait la même réponse : en plus, légende trop longue ou trop de mentions.
NO_RETRY = STOP_TODAY | {2207010, 2207040}


class ApiError(Exception):
    """Instagram a répondu par une erreur (donc la demande a été refusée)."""

    def __init__(self, message, code=None, subcode=None, http=None):
        super().__init__(message)
        self.code, self.subcode, self.http = code, subcode, http

    @property
    def refused(self):
        """True = refus net. False = erreur du serveur Instagram (HTTP 5xx, codes -2 à 2) : l'action a peut-être eu
        lieu quand même."""
        return self.http is not None and 400 <= self.http < 500 and self.code not in (None, -2, -1, 1, 2)

    @property
    def permanent(self):
        """True = inutile de réessayer tout de suite : jeton expiré ou refusé (102, 190, HTTP 401), droit manquant
        (10, 200 à 299, HTTP 403), limite de publications atteinte, compte bloqué, légende refusée."""
        code = self.code if isinstance(self.code, int) else 0
        return self.http in (401, 403) or code in (10, 102, 190) or 200 <= code <= 299 or self.subcode in NO_RETRY


def explain(error, http):
    code, sub = error.get("code"), error.get("error_subcode")
    if sub in REASONS:
        text = REASONS[sub]
    elif code == 190:
        text = "jeton Meta refusé (expiré ou supprimé) : il faut en générer un nouveau"
    elif code in (10, 200):
        text = "droit manquant pour le jeton Meta (instagram_basic et instagram_content_publish sont nécessaires)"
    elif code in (4, 17, 32, 613):
        text = "trop de demandes à Instagram, il faut attendre"
    else:
        text = error.get("error_user_msg") or error.get("message") or "erreur sans explication"
    return web.redact(f"{text} [HTTP {http}, code {code}, sous-code {sub}]")[:400]


def same_caption(a, b):
    """Instagram retire les @ et peut changer les espaces : on compare sans eux."""
    def clean(text):
        return "".join(unicodedata.normalize("NFKC", text or "").replace("@", "").split()).casefold()
    return clean(a) == clean(b)


class Api:
    def __init__(self, owner_id, token, allow_publish=False, http=web.request):
        self.owner_id = owner_id
        self._token = token
        self._allow_publish = allow_publish
        self._http = http

    def __repr__(self):
        return "Api(<masqué>)"

    def _call(self, method, path, params):
        query = urllib.parse.urlencode(params)
        url, data, headers = f"{GRAPH}/{path}", None, {"Authorization": f"Bearer {self._token}"}
        if method == "GET":
            url += f"?{query}"
        else:
            data = query.encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        status, _, body = self._http(method, url, headers, data, 60)
        result = web.parse_json(body)
        error = result.get("error")
        if status != 200 or error:
            error = error if isinstance(error, dict) else {"message": "réponse illisible"}
            raise ApiError(explain(error, status), error.get("code"), error.get("error_subcode"), status)
        return result

    # ---------- Lecture ----------

    def username(self):
        return self._call("GET", self.owner_id, {"fields": "username"}).get("username")

    def container(self, container_id):
        """{"status_code": FINISHED / IN_PROGRESS / ERROR / EXPIRED / PUBLISHED, "status": détail}"""
        return self._call("GET", container_id, {"fields": "status_code,status"})

    def recent(self):
        """Dernières publications du compte, la plus récente d'abord."""
        return self._call("GET", f"{self.owner_id}/media", {
            "fields": "id,caption,permalink,timestamp,media_product_type", "limit": 25}).get("data", [])

    def permalink(self, media_id):
        return self._call("GET", media_id, {"fields": "permalink"}).get("permalink")

    def quota(self):
        data = self._call("GET", f"{self.owner_id}/content_publishing_limit", {"fields": "quota_usage,config"})
        return (data.get("data") or [{}])[0]

    def token_info(self):
        """Droits et date d'expiration du jeton (jamais le jeton lui-même)."""
        data = self._call("GET", "debug_token", {"input_token": self._token}).get("data", {})
        return {k: data.get(k) for k in ("type", "is_valid", "expires_at", "data_access_expires_at", "scopes")}

    # ---------- Préparation (rien n'est visible sur le compte) ----------

    def create_container(self, caption, thumb_offset=None, video_url=None):
        """Renvoie (id, adresse où envoyer le fichier), ou (id, None) si Instagram vient lire video_url.
        thumb_offset : l'image de couverture, en millisecondes depuis le début."""
        params = {"media_type": "REELS", "caption": caption, "share_to_feed": "true"}
        params.update({"video_url": video_url} if video_url else {"upload_type": "resumable"})
        if thumb_offset is not None:
            params["thumb_offset"] = int(thumb_offset)
        result = self._call("POST", f"{self.owner_id}/media", params)
        if video_url:
            return result["id"], None
        uri = result.get("uri") or f"https://{UPLOAD_HOST}/ig-api-upload/{VERSION}/{result['id']}"
        parts = urllib.parse.urlsplit(uri)
        if parts.scheme != "https" or parts.hostname != UPLOAD_HOST:  # le jeton n'est envoyé qu'à Meta
            raise ApiError("adresse d'envoi inattendue donnée par Instagram")
        return result["id"], uri

    def upload(self, uri, path):
        size = path.stat().st_size
        with open(path, "rb") as f:
            status, _, body = self._http("POST", uri, {
                "Authorization": f"OAuth {self._token}", "offset": "0", "file_size": str(size),
                "Content-Type": "application/octet-stream", "Content-Length": str(size)}, f, 600)
        result = web.parse_json(body)
        if status != 200 or not result.get("success"):
            detail = (result.get("debug_info") or {}).get("message") or json.dumps(result)
            raise ApiError(web.redact(f"envoi de la vidéo refusé [HTTP {status}] {detail}")[:400], http=status)

    # ---------- Publication ----------

    def publish(self, container_id):
        """Rend le Reel public. Renvoie l'id du média."""
        if not self._allow_publish:
            raise RuntimeError("publication interdite dans ce mode")
        media_id = self._call("POST", f"{self.owner_id}/media_publish", {"creation_id": container_id}).get("id")
        if not media_id:
            raise ApiError("réponse sans identifiant de publication")
        return media_id


def parse_time(value):
    """« 2026-12-24T17:30:05+0000 » ou ISO -> date avec fuseau."""
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
