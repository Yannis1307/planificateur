"""Le dépôt : réglages et état (branche « state »), fichiers en attente (pièces jointes d'une « release »).

Le dépôt est PUBLIC : tout y est chiffré (vault.py), avec des noms neutres ou tirés au hasard.
L'état est toujours lu et écrit par l'API, jamais depuis la copie du dépôt : un passage qui a attendu son tour aurait
sinon une copie périmée. Chaque écriture donne la version lue (sha) : si quelqu'un a écrit entre-temps, GitHub refuse,
et la modification est refaite sur la version à jour.
"""
import base64
import datetime as dt
import json
import re
import secrets
import urllib.parse

from . import web

API = "https://api.github.com"
UPLOADS = "https://uploads.github.com"
BRANCH = "state"
LATER = "later.yml"
LINK = "tmp-"   # brouillons de « release » des liens temporaires
BLOCK = 8192   # le texte est complété à un multiple de cette taille : la longueur ne dit rien du contenu
AUTHOR = {"name": "Yannis1307", "email": "206321294+Yannis1307@users.noreply.github.com"}


class RepoError(Exception):
    """GitHub a refusé une opération (message privé)."""


def new_state():
    return {"videos": [], "last_result": None, "alerts": {}}


class Repo:
    def __init__(self, name, token, vault, http=web.request):
        self.name = name
        self._token, self._vault, self._http = token, vault, http

    def __repr__(self):
        return "Repo(<masqué>)"

    def _headers(self, accept="application/vnd.github+json"):
        return {"Authorization": f"Bearer {self._token}", "Accept": accept, "X-GitHub-Api-Version": "2022-11-28"}

    def _call(self, method, path, payload=None, ok=(200, 201, 204)):
        data = json.dumps(payload).encode() if payload is not None else None
        status, _, body = self._http(method, f"{API}/repos/{self.name}{path}", self._headers(), data)
        result = web.parse_json(body)
        if status not in ok:
            message = result.get("message", "") if isinstance(result, dict) else ""
            raise RepoError(f"GitHub a refusé {method} {path.split('?')[0]} (HTTP {status}) : {web.redact(message)[:200]}")
        return status, result

    # ---------- Réglages et état, chiffrés ----------

    def _read(self, account, kind):
        """(contenu, sha), ou (None, None) si le fichier n'existe pas."""
        status, result = self._call("GET", f"/contents/data/{account}/{kind}.bin?ref={BRANCH}", ok=(200, 404))
        if status == 404:
            return None, None
        blob = base64.b64decode(result["content"])
        return json.loads(self._vault.open(blob, f"{account}/{kind}")), result["sha"]

    def _write(self, account, kind, content, sha):
        """False si quelqu'un a écrit entre-temps."""
        text = json.dumps(content, ensure_ascii=False).encode()
        text += b" " * (-len(text) % BLOCK)
        payload = {"message": "maj", "branch": BRANCH, "author": AUTHOR, "committer": AUTHOR,
                   "content": base64.b64encode(self._vault.seal(text, f"{account}/{kind}")).decode()}
        if sha:
            payload["sha"] = sha
        return self._call("PUT", f"/contents/data/{account}/{kind}.bin", payload, ok=(200, 201, 409))[0] != 409

    def read_settings(self, account):
        settings, _ = self._read(account, "settings")
        if settings is None:
            raise RepoError("réglages du compte absents du dépôt")
        return settings

    def write_settings(self, account, settings):
        """Enregistre les réglages s'ils ont changé."""
        current, sha = self._read(account, "settings")
        if current != settings and not self._write(account, "settings", settings, sha):
            raise RepoError("les réglages n'ont pas pu être enregistrés, relancez")

    def read_state(self, account):
        return self._read(account, "state")[0] or new_state()

    def update_state(self, account, change):
        """Relit l'état, applique change(état), l'enregistre. Renvoie l'état enregistré.
        change() peut lever une exception pour tout annuler ; elle peut être appelée plusieurs fois."""
        for _ in range(6):
            state, sha = self._read(account, "state")
            state = state or new_state()
            before = json.dumps(state, sort_keys=True)
            change(state)
            if sha and json.dumps(state, sort_keys=True) == before:
                return state  # rien n'a changé : pas de commit inutile
            if self._write(account, "state", state, sha):
                return state
        raise RepoError("l'état n'a pas pu être enregistré (trop d'écritures en même temps)")

    # ---------- Passages de GitHub Actions ----------

    def last_run(self, workflow):
        """Dernier passage terminé : {"at", "ok", "started"}. started=False : GitHub n'a même pas lancé la machine,
        donc aucun message n'a pu partir. None s'il n'y en a pas encore."""
        runs = self._call("GET", f"/actions/workflows/{workflow}/runs?status=completed&per_page=1")[1]["workflow_runs"]
        if not runs:
            return None
        run = runs[0]
        ok = run["conclusion"] in ("success", "cancelled")
        jobs = [] if ok else self._call("GET", f"/actions/runs/{run['id']}/jobs")[1]["jobs"]
        return {"at": run["created_at"], "ok": ok, "started": ok or any(j["steps"] for j in jobs)}

    def workflow_state(self, workflow):
        """active, disabled_manually (pause) ou disabled_inactivity (GitHub, après 60 jours sans activité)."""
        return self._call("GET", f"/actions/workflows/{workflow}")[1]["state"]

    def enable_workflow(self, workflow):
        self._call("PUT", f"/actions/workflows/{workflow}/enable")

    # ---------- Passages différés (later.yml) : lancés d'avance, chacun attend le minuteur de son environnement ----------

    def delayed(self):
        """[(environnement, heure de départ)] des passages qui attendent, du plus proche au plus lointain."""
        runs = self._call("GET", f"/actions/workflows/{LATER}/runs?per_page=100")[1]["workflow_runs"]
        found = []
        for run in runs:
            if run["status"] == "completed":
                continue
            for item in self._call("GET", f"/actions/runs/{run['id']}/pending_deployments")[1]:
                if item.get("wait_timer_started_at"):
                    started = dt.datetime.fromisoformat(item["wait_timer_started_at"].replace("Z", "+00:00"))
                    found.append((item["environment"]["name"], started + dt.timedelta(minutes=item["wait_timer"])))
        return sorted(found, key=lambda x: (x[1], x[0]))

    def set_timer(self, name, minutes):
        """Crée l'environnement et son minuteur. Jamais sur un environnement où un passage attend déjà."""
        result = self._call("PUT", f"/environments/{name}", {"wait_timer": minutes})[1]
        if [r["wait_timer"] for r in result.get("protection_rules") or [] if r["type"] == "wait_timer"] != [minutes]:
            raise RepoError("GitHub n'a pas enregistré un minuteur : rien n'est lancé pour ce jour")

    def start_delayed(self, names, ref="main"):
        self._call("POST", f"/actions/workflows/{LATER}/dispatches", {"ref": ref, "inputs": {"slots": json.dumps(names)}})

    def environments(self):
        return [e["name"] for e in self._call("GET", "/environments?per_page=100")[1]["environments"]]

    def delete_environment(self, name):
        self._call("DELETE", f"/environments/{name}", ok=(204, 404))

    # ---------- Fichiers en attente, chiffrés ----------

    def release_id(self, tag, create=False):
        status, result = self._call("GET", f"/releases/tags/{urllib.parse.quote(tag)}", ok=(200, 404))
        if status == 200:
            return result["id"]
        if not create:
            return None
        return self._call("POST", "/releases", {"tag_name": tag, "name": tag, "prerelease": True,
                                                "body": "Fichiers de travail chiffrés."})[1]["id"]

    def assets(self, release_id):
        return self._call("GET", f"/releases/{release_id}/assets?per_page=100")[1]

    def upload_file(self, release_id, data):
        """Chiffre puis envoie. Renvoie {"asset_id", "file"} ; « file » est un nom tiré au hasard."""
        name = secrets.token_hex(12)
        blob = self._vault.seal(data, f"file/{name}")
        url = f"{UPLOADS}/repos/{self.name}/releases/{release_id}/assets?name={name}.bin"
        status, _, body = self._http("POST", url, {**self._headers(), "Content-Type": "application/octet-stream",
                                                   "Content-Length": str(len(blob))}, blob, 900)
        asset = web.parse_json(body)
        if status != 201 or asset.get("size") != len(blob):
            raise RepoError(f"envoi vers GitHub raté (HTTP {status}) : {web.redact(asset.get('message', ''))[:200]}")
        return {"asset_id": asset["id"], "file": name}

    def download_file(self, asset_id, name):
        """Télécharge et déchiffre en mémoire (contenu modifié ou incomplet : VaultError)."""
        url = f"{API}/repos/{self.name}/releases/assets/{asset_id}"
        status, headers, blob = self._http("GET", url, self._headers("application/octet-stream"), None, 300)
        if status in (301, 302, 307):  # adresse temporaire signée : surtout sans l'en-tête Authorization
            location = next(v for k, v in headers.items() if k.lower() == "location")
            status, _, blob = self._http("GET", location, {}, None, 300)
        if status != 200:
            raise RepoError(f"fichier introuvable dans le stock (HTTP {status})")
        return self._vault.open(blob, f"file/{name}")

    # ---------- Lien temporaire : UNE vidéo lisible, le temps qu'Instagram vienne la chercher ----------

    def open_link(self, data, now):
        """Dépose la vidéo dans un BROUILLON de « release » : invisible sans être connecté au dépôt, absent de toutes les
        listes publiques. GitHub en donne un lien impossible à deviner, pour ce seul fichier. Le fichier est effacé juste
        après, mais les serveurs de GitHub en gardent un moment une copie à cette même adresse (mesuré le 31/12/2026) :
        l'adresse n'est donc écrite que dans l'état chiffré, le temps de vérifier qu'elle ne répond plus.
        Renvoie {"release_id", "asset_id", "url"}. En cas d'échec, rien ne reste."""
        name = f"{LINK}{int(now.timestamp())}-{secrets.token_hex(12)}"   # l'heure sert à forgotten_links
        draft = self._call("POST", "/releases", {"tag_name": name, "name": name, "draft": True})[1]
        link = {"release_id": draft["id"], "asset_id": None, "url": None}
        try:
            if draft.get("draft") is not True:
                raise RepoError("GitHub n'a pas gardé le brouillon privé : aucun lien")
            url = f"{UPLOADS}/repos/{self.name}/releases/{draft['id']}/assets?name={secrets.token_hex(12)}.mp4"
            status, _, body = self._http("POST", url, {**self._headers(), "Content-Type": "video/mp4",
                                                       "Content-Length": str(len(data))}, data, 300)
            asset = web.parse_json(body)
            link["asset_id"] = asset.get("id")
            if status != 201 or asset.get("size") != len(data):
                raise RepoError(f"dépôt du fichier temporaire raté (HTTP {status})")
            status, headers, _ = self._http("GET", f"{API}/repos/{self.name}/releases/assets/{asset['id']}",
                                            self._headers("application/octet-stream"), None, 60)
            link["url"] = next((v for k, v in headers.items() if k.lower() == "location"), None)
            if status not in (301, 302, 307) or not (link["url"] or "").startswith("https://"):
                raise RepoError(f"GitHub n'a pas donné de lien temporaire (HTTP {status})")
        except BaseException:
            self.close_link(link)
            raise
        return link

    def close_link(self, link):
        """Efface le fichier puis son brouillon, et vérifie. True : GitHub ne les a plus. Ne lève jamais d'erreur."""
        for _ in range(3):
            try:
                if link["asset_id"]:
                    self.delete_asset(link["asset_id"])
                self._call("DELETE", f"/releases/{link['release_id']}", ok=(204, 404))
                left = [self._call("GET", f"/releases/{link['release_id']}", ok=(200, 404))[0]]
                if link["asset_id"]:
                    left.append(self._call("GET", f"/releases/assets/{link['asset_id']}", ok=(200, 404))[0])
                if set(left) == {404}:
                    return True
            except (RepoError, web.NetError):
                pass
        return False

    def link_answers(self, link):
        """Le lien donne-t-il encore la vidéo ? (un seul octet demandé)"""
        return self._http("GET", link["url"], {"Range": "bytes=0-0"}, None, 30)[0] in (200, 206)

    def forgotten_links(self, before):
        """Brouillons d'un passage coupé net, créés avant ce moment. Rien d'autre que les nôtres."""
        found = []
        for release in self._call("GET", "/releases?per_page=100")[1]:
            made = re.fullmatch(LINK + r"(\d+)-\w+", release["tag_name"]) if release.get("draft") is True else None
            if made and int(made[1]) < before.timestamp():
                found.append({"release_id": release["id"], "url": None,
                              "asset_id": next((a["id"] for a in release["assets"]), None)})
        return found

    def delete_asset(self, asset_id):
        self._call("DELETE", f"/releases/assets/{asset_id}", ok=(204, 404))
