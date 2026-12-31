"""Vérification complète SANS publier : compte, droits du jeton, fichier donné par un lien temporaire jusqu'à FINISHED
(et par l'envoi direct si le lien échoue), messagerie.
Le client est créé sans le droit de publier (allow_publish=False). Le fichier préparé expire seul en 24 h.
Journal public : phrases fixes seulement. En cas de problème, les détails partent dans la messagerie privée."""
import tempfile
from pathlib import Path

from . import plan, web
from .api import ApiError
from .journal import log
from .repo import RepoError
from .run import Clock, link_is_dead, send_by_link
from .vault import VaultError

TEST_TAG = "files-check"
NEEDED = {"instagram_basic", "instagram_content_publish"}


def check(account_id, account, repo, api, messages, clock=None):
    clock = clock or Clock()
    problems = []

    def result(ok, good, bad, detail=""):
        log(good if ok else bad)
        if not ok:
            problems.append(detail or bad)

    try:
        username = api.username()
        result(username == account["username"], "check_account_ok", "check_account_bad", f"compte trouvé : {username}")
        if username == account["username"]:  # sinon, surtout ne rien envoyer
            check_token(api, result, messages, account)
            check_file(account_id, repo, api, clock, result)
        log("check_not_published")
    except (ApiError, RepoError, VaultError, web.NetError) as exc:
        log("failed")
        problems.append(str(exc))
    result(messages.reachable(), "check_messages_ok", "check_messages_bad")
    if problems:
        messages.send(f"🔧 {account['label']} : vérification ratée (rien n'a été publié).\n" + "\n".join(problems))
    log("check_failure" if problems else "check_success")
    return 1 if problems else 0


def check_token(api, result, messages, account):
    try:
        info = api.token_info()
    except ApiError:
        log("check_token_unknown")
        return
    expires = info.get("expires_at")
    if expires:
        log("check_token_expires")
        day = plan.dt.datetime.fromtimestamp(expires, plan.PARIS)
        messages.send(f"🔧 {account['label']} : le jeton Meta expire le {day:%d/%m/%Y}. Il faudra le renouveler avant.")
    else:
        log("check_token_forever" if expires == 0 else "check_token_unknown")
    missing = NEEDED - set(info.get("scopes") or [])
    result(not missing, "check_scopes_ok", "check_scopes_bad", "droits manquants : " + ", ".join(sorted(missing)))


def check_file(account_id, repo, api, clock, result):
    """Toutes les vidéos en attente (10 au plus), sinon la vidéo de test."""
    videos = [v for v in plan.queue(repo.read_state(account_id)) if v.get("asset_id")][:10]
    if not videos:
        release = repo.release_id(TEST_TAG)
        videos = [{"name": "test", "caption": "Test technique", "asset_id": a["id"], "file": a["name"].removesuffix(".bin")}
                  for a in (repo.assets(release) if release else [])[:1]]
    if not videos:
        result(False, "", "check_file_missing")
    sent, links = [], []
    for video in videos:
        data = repo.download_file(video["asset_id"], video["file"])
        try:
            links.append(send_by_link(repo, api, clock, video, data)[1])
            result(links[-1]["deleted"], "check_link_ok", "link_left", f"{video['name']} : fichier temporaire pas effacé")
            continue
        except (ApiError, RepoError, web.NetError) as exc:
            result(False, "", "check_link_bad", f"{video['name']} : {exc}")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "video.mp4"
            path.write_bytes(data)
            container_id, uri = api.create_container(video["caption"], video.get("thumb_offset"))
            api.upload(uri, path)
        log("check_file_ok")
        sent.append((video["name"], container_id))
    for name, container_id in sent:
        status = {}
        for pause in (5, 15, 30, 60, 60, 60, 60, 60, 60):
            status = api.container(container_id)
            if status.get("status_code") != "IN_PROGRESS":
                break
            log("check_state_IN_PROGRESS")
            clock.sleep(pause)
        result(status.get("status_code") == "FINISHED", "check_state_FINISHED", "check_state_other",
               f"{name} : {status.get('status_code')} : {status.get('status')}")
    for link in links:
        result(link_is_dead(repo, clock, link), "check_link_dead_ok", "check_link_dead_bad", "le lien temporaire répond encore")
