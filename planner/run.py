"""Un passage pour un compte : au plus UNE publication par jour, jamais de doublon.

Déroulé :
  1. une demande de publication précédente est restée sans résultat ? On vérifie d'abord sur Instagram ;
  2. rien avant la date de début, rien si c'est déjà fait aujourd'hui, rien hors de la plage horaire ;
  3. préparation (invisible) : la vidéo du jour est envoyée, jusqu'à FINISHED ;
  4. attente de l'heure exacte ;
  5. la tentative est ENREGISTRÉE, puis media_publish.

Le journal de ce programme est PUBLIC : log() n'écrit que des phrases fixes (journal.py). Les détails ne vont que dans la messagerie privée et dans l'état chiffré.
"""
import datetime as dt
import tempfile
import time
from pathlib import Path

from . import plan, web
from .api import STOP_TODAY, ApiError, parse_time, same_caption
from .journal import log
from .repo import RepoError
from .vault import VaultError

RUN_SECONDS = 50 * 60           # le workflow est coupé à 55 min : on s'arrête avant
PREPARE_BEFORE = dt.timedelta(hours=1)
CONTAINER_LIFE = dt.timedelta(hours=20)   # effacé au bout de 24 h
SETTLE = dt.timedelta(minutes=2)          # délai avant de croire « pas publié »
MAX_BAD_DAYS = 2   # une vidéo refusée ce nombre de JOURS différents est mise de côté
SEND_PAUSES = (20, 45, 90, 180)   # entre deux essais d'envoi du fichier : 5 essais en tout
LINK_PAUSES = (5, 5, 5, 10, 10, 15, 15, 30, 30, 30, 60, 60, 60)   # Instagram lit et prépare le fichier : 6 min au plus
SEND_MARGIN = 6 * 60              # un envoi peut durer 10 min au pire, et le workflow coupe 5 min après RUN_SECONDS


class Stop(Exception):
    """Fin normale du passage. Contient une clé de journal.MESSAGES."""


class Failure(Exception):
    """Échec à signaler dans la messagerie privée."""


class SendFailed(Failure):
    """Le fichier n'est pas parti, malgré les nouveaux essais : à signaler même avant l'heure prévue."""


def send_by_link(repo, api, clock, video, data, links, deadline=None):
    """Instagram vient lire la vidéo par un lien temporaire. Renvoie un conteneur FINISHED.
    Le fichier est effacé dès qu'Instagram a fini, ou en cas d'échec (ApiError, RepoError, NetError). Rien n'est publié.
    Le lien est ajouté à links, avec deleted=True si le fichier est bien effacé."""
    link = repo.open_link(data, clock.now())
    links.append(link)
    log("link_open")
    try:
        container_id, _ = api.create_container(video["caption"], video.get("thumb_offset"), link["url"])
        status = {}
        for pause in LINK_PAUSES:
            clock.sleep(pause)
            try:
                status = api.container(container_id)
            except web.NetError:
                continue               # une coupure ne dit rien du fichier : on redemande
            if status.get("status_code") != "IN_PROGRESS" or (deadline and clock.now() >= deadline):
                break
        if status.get("status_code") != "FINISHED":
            raise ApiError(web.redact(f"vidéo pas lue par le lien ({status.get('status_code')} : {status.get('status', '?')})"))
        log("link_read")
    finally:
        link["deleted"] = repo.close_link(link)
        log("link_deleted" if link["deleted"] else "link_left")
    return container_id


class Clock:
    def __init__(self):
        self.started = time.monotonic()

    def now(self):
        return dt.datetime.now(plan.PARIS)

    def sleep(self, seconds):
        time.sleep(max(0, seconds))

    def left(self):
        """Secondes restantes pour ce passage."""
        return RUN_SECONDS - (time.monotonic() - self.started)


def utc_iso(moment):
    return moment.astimezone(dt.timezone.utc).isoformat(timespec="seconds")


class Publisher:
    def __init__(self, account_id, account, repo, api, messages, clock=None):
        self.id, self.account, self.name = account_id, account, account["label"]
        self.repo, self.api, self.messages = repo, api, messages
        self.clock = clock or Clock()
        self.links = []        # liens temporaires de ce passage

    # ---------- État ----------

    def save(self, change):
        self.state = self.repo.update_state(self.id, change)
        return self.state

    def edit(self, video_id, **fields):
        def change(state):
            video = plan.find(state, video_id)
            if video is None:
                raise Stop("changed")
            video.update(fields)
        self.save(change)
        return plan.find(self.state, video_id)

    # ---------- Passage ----------

    def run(self):
        """0 = tout va bien (même s'il n'y avait rien à faire), 1 = échec."""
        try:
            return self.evening()
        finally:
            self.remember_links()

    def evening(self):
        try:
            self.state = self.repo.read_state(self.id)
            self.settle_previous()
            self.tidy()
            self.publish_today()
            return 0
        except Stop as reason:
            log(str(reason))
            return 0
        except (Failure, VaultError, ApiError, RepoError, web.NetError) as exc:
            log({ApiError: "failed_remote", RepoError: "failed_storage", web.NetError: "failed_network"}
                .get(type(exc), "failed"))
            self.report_failure(str(exc), early=isinstance(exc, SendFailed))
            return 1

    def publish_today(self):
        now = self.clock.now()
        today = now.date()
        if today < plan.start_date(self.account):
            raise Stop("too_early")
        if plan.published_on(self.state, today):
            raise Stop("done_today")
        if now < plan.moment(self.account, today) - PREPARE_BEFORE or now > plan.closing(self.account, today):
            raise Stop("out_of_hours")
        if (self.state["alerts"].get("blocked_until") or "") > today.isoformat():
            raise Stop("blocked")
        self.save(lambda s: plan.set_dates(s, today))
        waiting = plan.queue(self.state)
        if not waiting:
            self.stock_empty()
            raise Stop("nothing_left")
        video = waiting[0]
        if video["date"] > today.isoformat():
            raise Stop("nothing_today")
        video = self.prepare(video)
        self.wait_for(plan.moment(self.account, today))
        self.publish(video, today)

    # ---------- Préparation ----------

    def prepare(self, video):
        """Conteneur prêt (FINISHED). Réutilise celui d'un passage précédent s'il est encore bon."""
        box = video.get("container")
        if box and parse_time(box["created_at"]) + CONTAINER_LIFE < self.clock.now():
            box = None
        if not box:
            box = self.send_file(video)
            video = self.edit(video["id"], container=box)
        for pause in [5, 15, 30] + [60] * 12:
            status = self.api.container(box["id"])
            code = status.get("status_code")
            if code == "FINISHED":
                log("ready")
                return video
            if code != "IN_PROGRESS":
                self.rejected(video, f"Instagram n'a pas pu préparer la vidéo ({code} : {status.get('status', '?')})")
            if self.clock.left() < pause + 20:
                break
            self.clock.sleep(pause)
        raise Stop("still_processing")

    def send_file(self, video):
        with tempfile.TemporaryDirectory() as folder:
            data = self.repo.download_file(video["asset_id"], video["file"])
            container_id = self.send_link(video, data)
            if not container_id:                              # secours : l'envoi direct
                path = Path(folder) / "video.mp4"
                path.write_bytes(data)
                container_id = self.send_with_retries(video, path)
        log("file_sent")
        return {"id": container_id, "created_at": utc_iso(self.clock.now())}

    def send_link(self, video, data):
        """Conteneur prêt, ou None si le lien n'a pas marché."""
        try:
            return send_by_link(self.repo, self.api, self.clock, video, data, self.links,
                                plan.closing(self.account, self.clock.now().date()))
        except (ApiError, RepoError, web.NetError) as exc:
            if getattr(exc, "permanent", False):              # jeton, droit, limite : l'envoi direct dirait pareil
                raise SendFailed(str(exc)) from exc
            log("direct")
            return None

    def remember_links(self):
        """Tout à la fin : garde l'adresse (chiffrée) des liens de ce passage, pour vérifier plus tard qu'elle est morte."""
        new = [{"url": link["url"], "at": utc_iso(self.clock.now())} for link in self.links]
        try:
            if new:
                self.save(lambda s: s.update(links=[x for x in s.get("links", []) if x not in new] + new))
        except (VaultError, RepoError, web.NetError):
            log("cleanup_later")

    def forget_dead_links(self):
        dead = [x for x in self.state.get("links", []) if not self.repo.link_answers(x)]
        if dead:
            self.save(lambda s: s.update(links=[x for x in s.get("links", []) if x not in dead]))
        if dead or self.state.get("links"):
            log("link_alive" if self.state.get("links") else "link_dead")

    def send_with_retries(self, video, path):
        """Un conteneur NEUF à chaque essai. Rien n'est visible sur le compte à cette étape : recommencer est sans
        risque. La publication, elle, n'est jamais refaite ici (voir publish)."""
        for pause in (*SEND_PAUSES, None):
            try:
                container_id, uri = self.api.create_container(video["caption"], video.get("thumb_offset"))
                self.api.upload(uri, path)
                return container_id
            except (ApiError, web.NetError) as exc:
                if pause is None or getattr(exc, "permanent", False) or not self.time_to_retry(pause):
                    raise SendFailed(str(exc)) from exc
            log("retry")
            self.clock.sleep(pause)

    def time_to_retry(self, pause):
        now = self.clock.now()
        return (self.clock.left() >= pause + SEND_MARGIN
                and now + dt.timedelta(seconds=pause) < plan.closing(self.account, now.date()))

    def rejected(self, video, reason):
        """Le conteneur est inutilisable : l'essai suivant en créera un autre. Refusée 2 jours différents (et pas
        plusieurs fois le même soir : ce serait plutôt une panne d'Instagram), la vidéo est mise de côté."""
        today = self.clock.now().date()
        days = sorted(set(video.get("bad_days", [])) | {today.isoformat()})
        aside = len(days) >= MAX_BAD_DAYS

        def change(state):
            current = plan.find(state, video["id"])
            if not current or current["status"] != "planned" or current.get("container") != video["container"]:
                raise Stop("changed")  # un autre passage s'en occupe, ou l'a déjà publiée
            current.update(container=None, bad_days=days, error=reason, status="failed" if aside else "planned")
            if aside:
                plan.set_dates(state, today, keep=False)  # la suivante prend sa place dès aujourd'hui
        self.save(change)
        if aside:
            self.messages.send(f"⚠️ {self.name} : vidéo {video['name']} mise de côté, Instagram l'a refusée {len(days)} "
                         f"jours. {reason}\nLa suivante prend sa place. Pour la retenter : "
                         f"{self.account['sync_command']}")
        raise Failure(reason)

    def wait_for(self, target):
        seconds = (target - self.clock.now()).total_seconds()
        if seconds <= 0:
            return
        if seconds > self.clock.left():
            raise Stop("ready_later")
        log("waiting")
        while (seconds := (target - self.clock.now()).total_seconds()) > 0:
            self.clock.sleep(seconds)

    # ---------- Publication ----------

    def publish(self, video, today):
        now = self.clock.now()
        if now < plan.moment(self.account, max(today, plan.start_date(self.account))):
            raise Failure("sécurité : publication demandée avant l'heure prévue")

        def attempt(state):
            # Vérifié sur l'état À JOUR, au moment même où la tentative est enregistrée.
            current = plan.find(state, video["id"])
            if plan.published_on(state, today) or plan.in_progress(state):
                raise Stop("done_today")
            if not current or current["status"] != "planned" or current.get("container") != video["container"]:
                raise Stop("changed")
            current.update(status="publishing",
                           attempt={"at": utc_iso(now), "day": today.isoformat(), "container": video["container"]["id"]})
        self.save(attempt)
        log("attempt_saved")
        video = plan.find(self.state, video["id"])

        error = None
        try:
            media_id = self.api.publish(video["attempt"]["container"])
        except (ApiError, web.NetError) as exc:
            error, media_id = exc, None
        if media_id:
            self.published(video, media_id)
            return
        log("no_answer")
        refused = isinstance(error, ApiError) and error.refused
        for pause in (5, 20, 40, 65):  # au bout de 2 min (SETTLE), « pas publié » devient fiable
            self.clock.sleep(pause)
            verdict, media = self.check_attempt(video, trust_not_published=refused)
            if verdict == "published":
                self.published(video, (media or {}).get("id"), (media or {}).get("permalink"))
                return
            if verdict == "not_published":
                self.not_published(video, error)
                raise Failure(f"publication de {video['name']} refusée : {error}")
        raise Failure(f"résultat incertain pour {video['name']} ({error}). Rien ne repart avant d'avoir vérifié "
                      "sur Instagram")

    def check_attempt(self, video, trust_not_published=False):
        """La tentative a-t-elle abouti ? Deux preuves indépendantes : le statut du conteneur et la liste des
        publications récentes. ("published", média ou None), ("not_published", None) ou ("unknown", None)."""
        since = parse_time(video["attempt"]["at"])
        age = self.clock.now() - since
        known = {v.get("media_id") for v in self.state["videos"]}
        try:
            recent = [m for m in self.api.recent()
                      if m["id"] not in known and parse_time(m["timestamp"]) >= since - dt.timedelta(minutes=1)]
        except (ApiError, web.NetError):
            return "unknown", None
        media = next((m for m in recent if same_caption(m.get("caption"), video["caption"])), None)
        if media:
            return "published", media
        try:
            code = self.api.container(video["attempt"]["container"]).get("status_code")
        except web.NetError:
            return "unknown", None
        except ApiError:
            # Conteneur effacé (plus de 24 h) et rien dans les publications : pas publié.
            return ("not_published" if age > dt.timedelta(hours=25) else "unknown"), None
        if code == "PUBLISHED":
            return "published", None
        if code in ("FINISHED", "ERROR", "EXPIRED") and (trust_not_published or age >= SETTLE):
            return "not_published", None
        return "unknown", None

    def settle_previous(self):
        """Tentative restée sans résultat : on vérifie AVANT toute nouvelle publication."""
        video = plan.in_progress(self.state)
        if not video:
            return
        log("previous_attempt")
        age = self.clock.now() - parse_time(video["attempt"]["at"])
        if age < SETTLE:
            self.clock.sleep((SETTLE - age).total_seconds() + 1)
        verdict, media = self.check_attempt(video)
        if verdict == "published":
            self.published(video, (media or {}).get("id"), (media or {}).get("permalink"))
        elif verdict == "not_published":
            log("previous_not_done")
            self.not_published(video, None)
        else:
            raise Failure(f"résultat toujours incertain pour {video['name']} : rien n'est publié tant que la "
                          "vérification sur Instagram ne marche pas")

    def not_published(self, video, error):
        """Vérifié : rien n'est sorti. La vidéo redevient publiable."""
        stop = isinstance(error, ApiError) and error.subcode in STOP_TODAY
        # Le conteneur est gardé seulement s'il est encore bon : il ne peut servir qu'une fois.
        try:
            reusable = self.api.container(video["attempt"]["container"]).get("status_code") == "FINISHED"
        except (ApiError, web.NetError):
            reusable = False

        def change(state):
            current = plan.find(state, video["id"])
            current.update(status="planned", attempt=None, error=str(error) if error else None,
                           container=current["container"] if reusable else None)
            if stop:
                state["alerts"]["blocked_until"] = (self.clock.now().date() + dt.timedelta(days=1)).isoformat()
        self.save(change)

    def published(self, video, media_id, link=None):
        now = self.clock.now()
        if media_id and not link:
            try:
                link = self.api.permalink(media_id)
            except (ApiError, web.NetError):
                pass  # le Reel est en ligne : seul le lien manque

        def change(state):
            current = plan.find(state, video["id"])
            current.update(status="published", media_id=media_id, link=link, published_at=utc_iso(now),
                           published_day=current["attempt"]["day"], container=None, error=None, told=False)
            state["last_result"] = {"ok": True, "at": utc_iso(now), "name": video["name"], "link": link}
        self.save(change)
        log("done")
        self.tidy()

    # ---------- Après la publication : messages et ménage (refait au passage suivant si ça rate) ----------

    def tidy(self):
        try:                       # un passage coupé net a pu laisser son fichier temporaire
            for link in self.repo.forgotten_links(self.clock.now() - dt.timedelta(minutes=15)):
                if not self.repo.close_link(link):
                    log("link_left")
            self.forget_dead_links()
        except (RepoError, web.NetError):
            log("cleanup_later")
        for video in [v for v in self.state["videos"] if v["status"] == "published"]:
            fields = {}
            if video.get("asset_id"):
                try:
                    self.repo.delete_asset(video["asset_id"])
                    fields["asset_id"] = None
                except (RepoError, web.NetError):
                    log("cleanup_later")
            if video.get("told") is False and self.messages.send(self.published_text(video)):
                fields["told"] = True
            if fields:
                self.edit(video["id"], **fields)
        if any(v["status"] == "published" for v in self.state["videos"]) and not plan.queue(self.state):
            self.stock_empty()

    def published_text(self, video):
        left = plan.queue(self.state)
        after = (f"Stock : {len(left)} vidéo(s). Prochaine : {left[0]['name']}, {plan.day_text(left[0]['date'])} "
                 f"à {self.account['publish_at']}." if left else "C'était la dernière vidéo du stock.")
        link = video.get("link") or f"https://www.instagram.com/{self.account['username']}/"
        return f"✅ {self.name} : Reel {video['name']} publié\n{link}\n{after}"

    def stock_empty(self):
        """Un seul message, jusqu'à ce que le stock remonte."""
        if self.state["alerts"].get("stock_empty"):
            return
        if self.messages.send(f"📭 {self.name} : stock vide, plus rien à publier. Ajoutez des vidéos dans "
                              f"{self.account['folder']} puis tapez {self.account['sync_command']}"):
            self.save(lambda s: s["alerts"].update(stock_empty=True))

    def report_failure(self, reason, early=False):
        """Prévient une fois par jour pour une même raison (les passages de secours réessaient plusieurs fois).
        Avant l'heure de publication, seulement si le fichier n'est pas parti (early), et un seul message en tout."""
        now = self.clock.now()
        before = now < plan.moment(self.account, now.date())
        if before and not early:
            return  # encore rien de grave : les passages suivants réessaient avant l'heure de publication
        reason = web.redact(reason)[:600]
        try:
            told = self.repo.read_state(self.id)["alerts"].get("failures") or {}
        except (VaultError, RepoError, web.NetError):
            told = {}
        reasons = told.get("reasons", []) if told.get("day") == now.date().isoformat() else []
        if reason not in reasons and not (before and reasons):
            if self.messages.send(f"❌ {self.name} : échec. {reason}\nNouvel essai automatique plus tard ce soir s'il "
                            f"reste un passage, sinon demain à {self.account['publish_at']}."):
                reasons = reasons + [reason]

        def change(state):
            state["last_result"] = {"ok": False, "at": utc_iso(now), "reason": reason}
            state["alerts"]["failures"] = {"day": now.date().isoformat(), "reasons": reasons}
        try:
            self.save(change)
        except (VaultError, RepoError, web.NetError):
            log("failed_save")
