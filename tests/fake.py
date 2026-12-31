"""Faux monde pour les tests : GitHub, Instagram et Telegram en mémoire. Aucune vraie requête."""
import base64
import datetime as dt
import json
import urllib.parse

from planner import plan, web
from planner.api import Api
from planner.messages import Messages
from planner.repo import AUTHOR, BRANCH, Repo, new_state
from planner.run import RUN_SECONDS, Publisher
from planner.vault import Vault, new_key

ID = "account-1"
PRIVATE = "SECRET-PRIVE"   # présent dans tout ce qui est privé : ne doit jamais apparaître en clair
USERNAME = f"compte.{PRIVATE}"
ACCOUNT = {"network": "instagram", "instagram_id": "178", "username": USERNAME, "label": f"@{USERNAME}",
           "publish_at": "18:30", "start_date": "2026-12-24", "folder": "dossier", "sync_command": "commande"}
VAULT = Vault(new_key())
STATE = f"data/{ID}/state.bin"
SETTINGS = f"data/{ID}/settings.bin"


def at(text):
    return dt.datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=plan.PARIS)


class FakeClock:
    def __init__(self, world):
        self.world, self.start = world, world.time

    def now(self):
        return self.world.time.astimezone(plan.PARIS)

    def sleep(self, seconds):
        self.world.time += dt.timedelta(seconds=max(0, seconds))

    def left(self):
        return RUN_SECONDS - (self.world.time - self.start).total_seconds()


class World:
    def __init__(self, now="2026-12-24 18:19", videos=0, caption="Légende {n} @ami #mot SECRET-PRIVE"):
        self.time = at(now)
        self.files = {SETTINGS: VAULT.seal(json.dumps(ACCOUNT).encode(), f"{ID}/settings")}
        self.public = []           # tout ce qui est envoyé vers le dépôt public
        self.version = 0
        self.assets = {}
        self.containers = {}       # id -> {"status", "caption", "bytes"}
        self.media = []            # publications visibles sur le compte
        self.messages = []
        self.publish_calls = []    # (heure, état enregistré au moment de l'appel)
        self.publish_modes = []    # comportement des prochains media_publish ; vide = succès
        self.create_modes = []     # réponses aux prochaines créations de conteneur : (HTTP, erreur) ; vide = succès
        self.upload_modes = []     # réponses aux prochains envois de fichier : (HTTP, corps), "cut" ou "ok"
        self.uploads_seen = []     # (heure, conteneur) de chaque envoi, réussi ou non
        self.container_result = "FINISHED"
        self.link_works = False    # False : GitHub refuse le brouillon, donc envoi direct (la plupart des tests)
        self.link_result = "FINISHED"   # ce que dit Instagram du fichier lu par le lien
        self.link_asset = 0        # pour refuser d'effacer : nombre de prochains effacements ratés
        self.drafts = {}           # brouillons (invisibles du public) : id -> {"tag", "assets"}
        self.links_seen = []       # (heure, lien) de chaque lecture par Instagram
        self.link_ends = {}        # lien -> heure où il meurt (5 min, même si le fichier est effacé)
        self.media_down = False
        self.telegram_down = False
        self.before_write = None   # appelé une fois juste avant une écriture (écriture concurrente)
        self.username = USERNAME
        self.runs = []             # passages de GitHub Actions
        self.timers = {}           # environnements : nom -> minutes
        self.delayed = []          # lancements de later.yml : {nom: heure de départ}
        self.hidden_for = 0        # secondes pendant lesquelles GitHub ne montre pas encore un lancement
        self.refuse_dispatch = 0   # nombre de prochains lancements refusés
        self.workflow = "active"
        state = new_state()
        for n in range(1, videos + 1):
            self.assets[n] = VAULT.seal(b"video%d SECRET-PRIVE" % n, f"file/f{n}")
            state["videos"].append({"id": f"v{n}", "name": f"{n:02}", "caption": caption.format(n=n), "asset_id": n,
                                    "file": f"f{n}", "status": "planned"})
        plan.set_dates(state, dt.date(2026, 12, 24))
        self.put_state(state)

    # ---------- Passages différés ----------

    def waiting(self):
        """{environnement: heure de départ} de tout ce qui attend encore. Un double serait vu ici."""
        found = {}
        for run in self.delayed:
            for name, start in run["jobs"].items():
                if start > self.time:
                    assert name not in found, "deux passages dans le même environnement"
                    found[name] = start
        return found

    def environment(self, method, name, payload):
        if method == "PUT":
            assert name not in self.waiting(), "minuteur changé pendant qu'un passage attend"
            assert 1 <= payload["wait_timer"] <= 43200
            self.timers[name] = payload["wait_timer"]
            return 200, {"name": name, "protection_rules": [{"type": "wait_timer", "wait_timer": payload["wait_timer"]}]}
        assert method == "DELETE" and name not in self.waiting(), "environnement effacé pendant qu'un passage attend"
        return (204, b"") if self.timers.pop(name, None) else (404, {})

    def later(self, method, path, payload):
        if path.endswith("/dispatches"):
            if self.refuse_dispatch:
                self.refuse_dispatch -= 1
                return 500, {"message": "panne"}
            assert payload["ref"] == "main"
            names = json.loads(payload["inputs"]["slots"])
            assert len(set(names)) == len(names) <= 256
            sent = self.time.astimezone(dt.timezone.utc)      # GitHub compte en UTC : l'heure d'été ne change rien
            self.delayed.append({"at": sent, "timers": {n: self.timers[n] for n in names},
                                 "jobs": {n: sent + dt.timedelta(minutes=self.timers[n]) for n in names}})
            return 204, b""
        return 200, {"workflow_runs": [{"id": 900 + n, "status": "waiting" if any(s > self.time for s in run["jobs"].values()) else "completed"}
                                       for n, run in enumerate(self.delayed) if self.time >= run["at"] + dt.timedelta(seconds=self.hidden_for)]}

    def pending(self, number):
        run = self.delayed[number - 900]
        return 200, [{"environment": {"name": n}, "wait_timer": run["timers"][n],
                      "wait_timer_started_at": run["at"].astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
                     for n, start in run["jobs"].items() if start > self.time]

    # ---------- Accès pour les tests ----------

    @property
    def state(self):
        return json.loads(VAULT.open(self.files[STATE], f"{ID}/state"))

    def put_state(self, state):
        self.version += 1
        self.files[STATE] = VAULT.seal(json.dumps(state).encode(), f"{ID}/state")

    def video(self, n):
        return plan.find(self.state, f"v{n}")

    def video_named(self, name):
        return next(v for v in self.state["videos"] if v["name"] == name)

    def run(self, now=None):
        if now:
            self.time = at(now)
        repo = Repo("moi/depot", "ghs", VAULT, self.http)
        api = Api("178", "tok", allow_publish=True, http=self.http)
        return Publisher(ID, ACCOUNT, repo, api, Messages("bot", "42", self.http), FakeClock(self)).run()

    # ---------- Réseau ----------

    def http(self, method, url, headers=None, data=None, timeout=60, save_to=None):
        self.time += dt.timedelta(seconds=1)
        parts = urllib.parse.urlsplit(url)
        if parts.hostname.endswith("github.com") and not self.hidden(parts.path):
            self.public.append(url.encode() + b" " + (data or b""))
        query = dict(urllib.parse.parse_qsl(parts.query))
        handler = {"api.github.com": self.github, "graph.facebook.com": self.graph,
                   "rupload.facebook.com": self.rupload, "api.telegram.org": self.telegram,
                   "uploads.github.com": self.uploads, "storage.test": self.storage,
                   "release-assets.githubusercontent.com": self.signed}[parts.hostname]
        if parts.hostname == "release-assets.githubusercontent.com":
            query = url
        status, body = handler(method, parts.path, query, headers or {}, data)
        out = {"Location": body if body else "https://storage.test" + parts.path} if status == 302 else {}
        if status == 302:
            body = b""
        return status, out, body if isinstance(body, bytes) else json.dumps(body).encode()

    # ---------- Lien temporaire ----------

    def hidden(self, path):
        """Ce qui touche un brouillon n'est visible que de nous."""
        return any(f"/releases/{n}/" in path + "/" or any(path.endswith(f"/assets/{a}") for a in d["assets"])
                   for n, d in self.drafts.items())

    def draft(self, method, path, payload):
        """Réponse si la demande concerne un brouillon, sinon None."""
        if path == "/releases" and method == "POST":
            assert payload["draft"] is True, "le fichier temporaire serait public"
            if not self.link_works:
                return 500, {"message": "panne"}
            number = 5000 + len(self.drafts) + len(self.links_seen) * 10
            self.drafts[number] = {"tag": payload["tag_name"], "assets": {}}
            return 201, {"id": number, "draft": True}
        if path == "/releases":
            return 200, [{"id": 1, "draft": False, "tag_name": "files-account-1", "assets": []}] + [
                {"id": n, "draft": True, "tag_name": d["tag"], "assets": [{"id": a} for a in d["assets"]]}
                for n, d in self.drafts.items()]
        parts = path.split("/")
        if parts[1] != "releases" or not parts[-1].isdigit() or int(parts[-1]) < 5000:
            return None
        number = int(parts[-1])
        if method == "DELETE" and self.link_asset:
            self.link_asset -= 1
            return 500, {"message": "panne"}
        if parts[2] != "assets":
            if number not in self.drafts:
                return 404, {}
            return (204, b"") if method == "DELETE" and self.drafts.pop(number) else (200, {"id": number})
        owner = next((d for d in self.drafts.values() if number in d["assets"]), None)
        if not owner:
            return 404, {}
        if method == "DELETE":
            del owner["assets"][number]
            return 204, b""
        url = f"https://release-assets.githubusercontent.com/{number}?sig=SIGNATURE-{number}"
        self.link_ends[url] = (self.time + dt.timedelta(minutes=5), owner["assets"][number])
        return 302, url

    def signed(self, method, path, url, headers, data):
        assert "Authorization" not in headers
        end, content = self.link_ends[url]
        return (206, content[:1]) if self.time < end else (403, b"")

    def github(self, method, path, query, headers, data):
        path = path.removeprefix("/repos/moi/depot")
        payload = json.loads(data) if data else {}
        if answer := self.draft(method, path, payload):
            return answer
        if path.startswith("/contents/"):
            name = path.removeprefix("/contents/")
            if method == "GET":
                if name not in self.files:
                    return 404, {}
                return 200, {"content": base64.b64encode(self.files[name]).decode(), "sha": str(self.version)}
            assert payload["branch"] == BRANCH and payload["author"] == payload["committer"] == AUTHOR
            if self.before_write:
                hook, self.before_write = self.before_write, None
                hook()
            if payload.get("sha") != str(self.version):
                return 409, {"message": "conflit"}
            self.version += 1
            self.files[name] = base64.b64decode(payload["content"])
            return 200, {}
        if path.startswith("/releases/assets/"):
            number = path.rsplit("/", 1)[1]
            if not number.isdigit() or (method == "GET" and int(number) not in self.assets):
                return 404, {"message": "Not Found"}
            number = int(number)
            if method == "DELETE":
                return (204, b"") if self.assets.pop(number, None) else (404, {})
            return 302, b""
        if path.startswith("/releases/tags/"):
            return 200, {"id": 1}
        if path == "/environments":
            return 200, {"environments": [{"name": n} for n in self.timers]}
        if path.startswith("/environments/"):
            return self.environment(method, path.removeprefix("/environments/"), payload)
        if path.startswith("/actions/workflows/later.yml/"):
            return self.later(method, path, payload)
        if path.endswith("/pending_deployments"):
            return self.pending(int(path.split("/")[3]))
        if path.endswith("/enable"):
            self.workflow = "active"
            return 204, b""
        if path.endswith("/runs"):
            return 200, {"workflow_runs": self.runs}
        if path.startswith("/actions/workflows/"):
            return 200, {"state": self.workflow}
        if path.startswith("/actions/runs/"):
            return 200, {"jobs": [{"steps": []}]}
        if path == "/releases/1/assets":
            return 200, [{"id": k, "name": f"f{k}.bin", "size": len(v)} for k, v in self.assets.items()]
        raise AssertionError(path)

    def uploads(self, method, path, query, headers, data):
        release = int(path.split("/")[-2])
        if release in self.drafts:
            number = release * 10
            self.drafts[release]["assets"][number] = data
            return 201, {"id": number, "size": len(data)}
        number = max(self.assets, default=0) + 1
        self.assets[number] = data
        return 201, {"id": number, "name": query["name"], "size": len(self.assets[number])}

    def storage(self, method, path, query, headers, data):
        assert "Authorization" not in headers  # le jeton GitHub ne part jamais vers un autre site
        return 200, self.assets[int(path.rsplit("/", 1)[1])]

    def rupload(self, method, path, query, headers, data):
        assert headers["Authorization"] == "OAuth tok" and headers["offset"] == "0"
        body = data.read()
        assert headers["file_size"] == str(len(body))
        self.uploads_seen.append((self.time, path.rsplit("/", 1)[1]))
        mode = self.upload_modes.pop(0) if self.upload_modes else "ok"
        if mode == "cut":
            raise web.NetError("coupure")
        if mode != "ok":
            return mode
        self.containers[path.rsplit("/", 1)[1]].update(bytes=body, status=self.container_result)
        return 200, {"success": True}

    def telegram(self, method, path, query, headers, data):
        if self.telegram_down:
            raise web.NetError("telegram")
        if path.endswith("sendMessage"):
            self.messages.append(json.loads(data)["text"])
        return 200, {"ok": True}

    def filled(self, box):
        """Le fichier vient d'arriver chez Instagram (test_race.py s'en sert)."""

    def make_public(self, container_id):
        box = self.containers[container_id]
        assert box["status"] == "FINISHED", "un conteneur ne peut être publié qu'une fois"
        box["status"] = "PUBLISHED"
        media_id = f"m{len(self.media) + 1}"
        self.media.insert(0, {"id": media_id, "caption": box["caption"].replace("@", "") + " ",
                              "permalink": f"https://www.instagram.com/reel/{media_id}/",
                              "timestamp": self.time.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")})
        return media_id

    def graph(self, method, path, query, headers, data):
        assert headers["Authorization"] == "Bearer tok"
        path = path.removeprefix("/v27.0/")
        params = dict(urllib.parse.parse_qsl(data.decode())) if data else query
        if path == "178/media" and method == "POST":
            link = params.get("video_url")
            assert params["media_type"] == "REELS" and (link or params["upload_type"] == "resumable")
            assert not (link and "upload_type" in params)
            assert params["share_to_feed"] == "true"
            if self.create_modes:
                status, error = self.create_modes.pop(0)
                return status, {"error": error}
            number = f"c{len(self.containers) + 1}"
            self.containers[number] = {"status": "IN_PROGRESS", "caption": params["caption"],
                                       "thumb_offset": params.get("thumb_offset")}
            if link:
                end, content = self.link_ends[link]
                assert self.time < end
                self.links_seen.append((self.time, link))
                self.containers[number].update(bytes=content, status=self.link_result)
                self.filled(self.containers[number])
                return 200, {"id": number}
            return 200, {"id": number, "uri": f"https://rupload.facebook.com/ig-api-upload/v27.0/{number}"}
        if path == "178/media":
            if self.media_down:
                raise web.NetError("graph")
            return 200, {"data": self.media}
        if path == "178/media_publish":
            self.publish_calls.append((self.time.astimezone(plan.PARIS), self.state))
            mode = self.publish_modes.pop(0) if self.publish_modes else "ok"
            if mode == "ok":
                return 200, {"id": self.make_public(params["creation_id"])}
            if mode == "lost_after":      # publiée, mais la réponse se perd
                self.make_public(params["creation_id"])
                raise web.NetError("coupure")
            if mode == "lost_before":     # jamais arrivée
                raise web.NetError("coupure")
            if mode == "http500_after":
                self.make_public(params["creation_id"])
                return 500, {"error": {"code": 1, "message": "unknown"}}
            code = -1 if mode == 2207001 else 9
            return 400, {"error": {"code": code, "error_subcode": mode, "message": "refus"}}
        if path == "178/content_publishing_limit":
            return 200, {"data": [{"quota_usage": 0, "config": {"quota_total": 50}}]}
        if path == "178":
            return 200, {"username": self.username, "id": "178"}
        if path == "debug_token":
            return 200, {"data": {"type": "SYSTEM_USER", "expires_at": 0,
                                  "scopes": ["instagram_basic", "instagram_content_publish"]}}
        if path in self.containers:
            return 200, {"status_code": self.containers[path]["status"], "status": "détail"}
        media = next((m for m in self.media if m["id"] == path), None)
        return (200, {"permalink": media["permalink"]}) if media else (400, {"error": {"code": 100}})
