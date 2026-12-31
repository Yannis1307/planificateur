import base64
import contextlib
import datetime as dt
import io
import re
import unittest
from pathlib import Path

from planner import journal, plan, web
from planner.api import Api
from planner.check import check
from planner.messages import Messages
from planner.repo import Repo
from planner.vault import Vault, VaultError, new_key
from tests.fake import ACCOUNT, ID, PRIVATE, VAULT, FakeClock, World, at

# La vraie réponse vue deux soirs de suite : le même fichier est passé plus tard.
REFUSED = (400, {"debug_info": {"retriable": False, "type": "ProcessingFailedError",
                                "message": "Request processing failed"}})
EVENING = ("17:52", "18:11", "18:24", "18:38", "19:08", "19:53", "20:53", "22:08")


class PublisherTest(unittest.TestCase):
    def setUp(self):
        self.output = io.StringIO()
        redirect = contextlib.redirect_stdout(self.output)
        redirect.__enter__()
        self.addCleanup(self.assert_log_is_public)
        self.addCleanup(redirect.__exit__, None, None, None)

    def assert_log_is_public(self):
        """Après CHAQUE test : le journal ne contient que des phrases fixes."""
        allowed = set(journal.MESSAGES.values())
        self.assertEqual([line for line in self.output.getvalue().splitlines() if line not in allowed], [])

    def evening(self, world, day, times=EVENING):
        """Toutes les exécutions d'une soirée, l'une après l'autre (jamais en même temps)."""
        for time in times:
            world.time = max(world.time, at(f"{day} {time}"))
            world.run()

    # ---------- Déroulé normal ----------

    def test_normal_evening(self):
        w = World(videos=3)
        self.evening(w, "2026-12-24")
        self.assertEqual(len(w.publish_calls), 1)
        when, saved = w.publish_calls[0]
        self.assertEqual(f"{when:%Y-%m-%d %H:%M}", "2026-12-24 18:30")
        self.assertEqual(saved["videos"][0]["status"], "publishing")  # tentative enregistrée AVANT media_publish
        v = w.video(1)
        self.assertEqual((v["status"], v["published_day"], v["asset_id"]), ("published", "2026-12-24", None))
        self.assertNotIn(1, w.assets)                                  # supprimée après publication
        self.assertEqual(sorted(w.assets), [2, 3])
        self.assertEqual(len(w.messages), 1)
        self.assertIn("https://www.instagram.com/reel/m1/", w.messages[0])
        self.assertIn("vendredi 25/12", w.messages[0])

    def test_too_early_only_prepares(self):
        w = World(videos=1)
        self.assertEqual(w.run("2026-12-24 17:35"), 0)   # trop tôt pour attendre 18:30 (50 min au plus)
        self.assertEqual(w.publish_calls, [])
        self.assertEqual(w.containers["c1"]["status"], "FINISHED")
        w.run("2026-12-24 17:52")
        self.assertEqual(len(w.containers), 1)   # le conteneur préparé est réutilisé
        self.assertEqual([f"{when:%H:%M}" for when, _ in w.publish_calls], ["18:30"])

    def test_one_per_day_in_name_order(self):
        w = World(videos=3)
        for day in ("2026-12-24", "2026-12-25", "2026-12-26", "2026-12-27"):
            self.evening(w, day)
        self.assertEqual([m["caption"].split()[1] for m in reversed(w.media)], ["1", "2", "3"])
        self.assertEqual([v["published_day"] for v in w.state["videos"]], ["2026-12-24", "2026-12-25", "2026-12-26"])
        self.assertEqual(sum("stock vide" in m for m in w.messages), 1)

    # ---------- Jamais trop tôt, jamais hors plage ----------

    def test_nothing_before_start(self):
        w = World(videos=2)
        for moment in ("2026-12-23 18:08", "2026-12-23 18:38", "2026-12-23 22:08", "2026-12-24 00:20",
                       "2026-12-24 10:00"):
            self.assertEqual(w.run(moment), 0)
        self.assertEqual((w.publish_calls, w.containers, w.messages), ([], {}, []))

    def test_backup_run_after_midnight_does_not_publish(self):
        w = World(videos=2)
        w.run("2026-12-25 00:15")  # secours du 24 lancé en retard par GitHub
        self.assertEqual(w.publish_calls, [])

    def test_late_github_publishes_at_once(self):
        w = World(videos=2)
        w.run("2026-12-24 20:53")
        self.assertEqual(len(w.media), 1)

    # ---------- Jour manqué ----------

    def test_missed_days_shift_without_burst(self):
        w = World(videos=3)
        self.evening(w, "2026-12-26")  # GitHub n'a rien lancé les 24 et 25
        self.assertEqual(len(w.media), 1)
        self.assertEqual([v["date"] for v in w.state["videos"]], ["2026-12-26", "2026-12-27", "2026-12-28"])
        self.evening(w, "2026-12-27")
        self.assertEqual(len(w.media), 2)

    # ---------- Résultat incertain ----------

    def test_lost_answer_but_published(self):
        for mode in ("lost_after", "http500_after"):
            with self.subTest(mode):
                w = World(videos=2)
                w.publish_modes = [mode]
                self.evening(w, "2026-12-24")
                self.assertEqual((len(w.publish_calls), len(w.media)), (1, 1))
                self.assertEqual(w.video(1)["link"], "https://www.instagram.com/reel/m1/")
                self.assertEqual(w.video(2)["status"], "planned")

    def test_lost_answer_and_not_published(self):
        w = World(videos=2)
        w.publish_modes = ["lost_before"]
        self.assertEqual(w.run("2026-12-24 18:19"), 1)
        self.assertEqual(w.video(1)["status"], "planned")   # vérifié sur Instagram après 2 minutes
        self.assertEqual(len(w.publish_calls), 1)
        w.run("2026-12-24 18:38")
        self.assertEqual((len(w.publish_calls), len(w.media), len(w.containers)), (2, 1, 1))

    def test_unknown_result_blocks_everything(self):
        w = World(videos=2)
        w.publish_modes = ["lost_after"]
        w.media_down = True
        self.evening(w, "2026-12-24")
        self.evening(w, "2026-12-25", ("18:19",))
        self.assertEqual(len(w.publish_calls), 1)
        self.assertEqual(w.video(1)["status"], "publishing")
        w.media_down = False
        self.evening(w, "2026-12-25", ("18:38",))
        self.assertEqual(w.video(1)["status"], "published")
        self.assertEqual(w.video(1)["published_day"], "2026-12-24")
        self.assertEqual(len(w.media), 2)               # la vidéo du 25 sort le 25, une seule

    def test_crash_right_after_publishing(self):
        """La machine GitHub meurt entre media_publish et l'enregistrement du résultat."""
        w = World(videos=2)
        w.run("2026-12-24 17:35")
        state = w.state
        state["videos"][0].update(status="publishing",
                                  attempt={"at": "2026-12-24T17:30:00+00:00", "day": "2026-12-24", "container": "c1"})
        w.put_state(state)
        w.time = at("2026-12-24 18:30")
        w.make_public("c1")
        self.evening(w, "2026-12-24", EVENING[3:])
        self.assertEqual((len(w.publish_calls), len(w.media)), (0, 1))
        self.assertEqual(w.video(1)["status"], "published")

    def test_same_caption_everywhere(self):
        w = World(videos=2, caption="Toujours pareil")
        self.evening(w, "2026-12-24")
        w.publish_modes = ["lost_before"]
        self.evening(w, "2026-12-25")   # le Reel d'hier (même légende) ne doit pas passer pour celui d'aujourd'hui
        self.assertEqual(len(w.media), 2)

    # ---------- Refus ----------

    def test_refused_then_retried(self):
        w = World(videos=2)
        w.publish_modes = [2207001]
        self.evening(w, "2026-12-24")
        self.assertEqual((len(w.publish_calls), len(w.media)), (2, 1))
        self.assertIn("erreur du serveur Instagram", w.messages[0])

    def test_account_blocked_stops_for_the_day(self):
        w = World(videos=2)
        w.publish_modes = [2207051]
        self.evening(w, "2026-12-24")
        self.assertEqual((len(w.publish_calls), len(w.messages)), (1, 1))
        self.evening(w, "2026-12-25")
        self.assertEqual(len(w.media), 1)
        self.assertEqual(w.video(2)["date"], "2026-12-26")

    def test_bad_file_is_put_aside(self):
        w = World(videos=2)
        w.container_result = "ERROR"
        self.evening(w, "2026-12-24")
        self.assertEqual(w.video(1)["status"], "planned")        # une panne d'un soir ne suffit pas
        self.assertEqual(sum("❌" in m for m in w.messages), 1)   # un seul message pour 8 passages
        w.run("2026-12-25 18:08")
        self.assertEqual(w.video(1)["status"], "failed")
        w.container_result = "FINISHED"
        self.evening(w, "2026-12-25", EVENING[1:])
        self.assertEqual((w.video(2)["status"], len(w.media)), ("published", 1))

    # ---------- Envoi du fichier : nouveaux essais ----------

    def pauses(self, w):
        """Secondes entre deux envois, à quelques secondes près (chaque appel du faux réseau dure 1 s)."""
        times = [when for when, _ in w.uploads_seen]
        return [(b - a).total_seconds() for a, b in zip(times, times[1:])]

    def test_upload_fails_twice_then_works(self):
        w = World(videos=2)
        w.upload_modes = [REFUSED, "cut"]
        self.assertEqual(w.run("2026-12-24 17:52"), 0)
        self.assertEqual([box for _, box in w.uploads_seen], ["c1", "c2", "c3"])   # un conteneur neuf à chaque fois
        self.assertEqual([round(p, -1) for p in self.pauses(w)], [20, 50])
        self.assertEqual([f"{when:%H:%M}" for when, _ in w.publish_calls], ["18:30"])
        self.assertEqual(len(w.media), 1)
        self.assertEqual([m[0] for m in w.messages], ["✅"])                        # aucune alerte
        self.assertEqual(self.output.getvalue().count("Nouvel essai.\n"), 2)

    def test_container_creation_is_retried_too(self):
        w = World(videos=1)
        w.create_modes = [(500, {"code": 2, "message": "unknown"})]
        self.assertEqual(w.run("2026-12-24 18:19"), 0)
        self.assertEqual((len(w.media), len(w.publish_calls)), (1, 1))

    def test_upload_always_fails(self):
        w = World(videos=2)
        w.upload_modes = [REFUSED] * 1000
        self.assertEqual(w.run("2026-12-24 17:52"), 1)
        self.assertEqual(len(w.uploads_seen), 5)
        for pause, wanted in zip(self.pauses(w), (20, 45, 90, 180), strict=True):
            self.assertAlmostEqual(pause, wanted, delta=5)
        self.assertLess(w.time, at("2026-12-24 18:30"))
        self.assertEqual(len(w.messages), 1)                # prévenu AVANT l'heure
        self.assertIn("Request processing failed", w.messages[0])
        self.evening(w, "2026-12-24", EVENING[1:])
        self.assertEqual((len(w.messages), w.publish_calls, w.media), (1, [], []))   # une seule fois dans la soirée
        self.assertEqual(w.video(1)["status"], "planned")
        w.upload_modes = []
        self.evening(w, "2026-12-25")
        self.assertEqual([m["caption"].split()[1] for m in w.media], ["1"])

    def test_one_early_warning_even_if_the_reason_changes(self):
        w = World(videos=1)
        w.upload_modes = [REFUSED] * 5 + ["cut"] * 5
        w.run("2026-12-24 17:35")
        w.run("2026-12-24 17:52")
        self.assertEqual((len(w.uploads_seen), len(w.messages)), (10, 1))

    def test_permanent_errors_are_not_retried(self):
        errors = {"jeton": (400, {"code": 190, "message": "expired"}),
                  "droit manquant": (400, {"code": 200, "message": "permission"}),
                  "droit manquant (403)": (403, {"code": 10, "message": "permission"}),
                  "limite du jour": (400, {"code": 9, "error_subcode": 2207042, "message": "limit"})}
        for name, error in errors.items():
            with self.subTest(name):
                w = World(videos=1)
                w.create_modes = [error]
                start = at("2026-12-24 17:52")
                self.assertEqual(w.run("2026-12-24 17:52"), 1)
                self.assertEqual((w.containers, w.publish_calls, len(w.messages)), ({}, [], 1))
                self.assertLess((w.time - start).total_seconds(), 20)

    def test_no_retry_without_enough_time_left(self):
        w = World(videos=1)
        w.upload_modes = [REFUSED] * 5
        original = w.rupload

        def slow(*args):                                    # chaque envoi met 10 min avant d'échouer (le maximum)
            w.time += dt.timedelta(minutes=10)
            return original(*args)
        w.rupload = slow
        w.run("2026-12-24 18:38")
        self.assertEqual(len(w.uploads_seen), 4)            # le cinquième serait coupé par GitHub au milieu
        self.assertLess(w.time, at("2026-12-24 19:28"))
        self.assertEqual((w.publish_calls, len(w.messages)), ([], 1))

    def test_no_retry_after_closing_time(self):
        w = World(videos=1)
        w.upload_modes = [REFUSED] * 5
        w.run("2026-12-24 23:29")
        self.assertLess(w.time, at("2026-12-24 23:31"))     # on ne glisse jamais vers le lendemain
        self.assertEqual(w.publish_calls, [])

    def test_publishing_is_never_retried_by_the_new_code(self):
        w = World(videos=1)
        w.upload_modes = [REFUSED]
        w.publish_modes = ["lost_before"] * 5
        self.assertEqual(w.run("2026-12-24 18:19"), 1)
        self.assertEqual((len(w.uploads_seen), len(w.publish_calls)), (2, 1))

    # ---------- Lien temporaire : Instagram vient lire la vidéo ----------

    def linked(self, **options):
        w = World(**options)
        w.link_works = True
        return w

    def test_link_is_used_first_and_erased_before_publishing(self):
        w = self.linked(videos=2)
        original, left = w.make_public, []
        w.make_public = lambda box: left.append(dict(w.drafts)) or original(box)
        self.assertEqual(w.run("2026-12-24 18:38"), 0)
        self.assertEqual((len(w.media), len(w.publish_calls), len(w.containers)), (1, 1, 1))
        self.assertEqual((len(w.links_seen), w.uploads_seen), (1, []))
        self.assertEqual(w.containers["c1"]["bytes"], b"video1 SECRET-PRIVE")       # cette vidéo, et elle seule
        self.assertEqual((left, w.drafts), ([{}], {}))
        log = self.output.getvalue()
        for text in ("Lien temporaire prêt.", "Fichier temporaire effacé."):
            self.assertEqual(log.count(text + "\n"), 1, text)

    def test_link_is_followed_until_it_is_dead(self):
        w = self.linked(videos=1)
        w.run("2026-12-24 18:38")
        self.assertEqual([x["url"] for x in w.state["links"]], [w.links_seen[0][1]])
        w.run("2026-12-24 19:08")
        self.assertEqual(len(w.state["links"]), 1)
        self.assertNotIn("Le lien temporaire ne répond plus.", self.output.getvalue())
        w.run("2026-12-24 21:00")
        self.assertEqual(w.state["links"], [])
        self.assertIn("Le lien temporaire ne répond plus.\n", self.output.getvalue())
        self.assertEqual(len(w.media), 1)

    def test_link_shows_no_key_and_no_name(self):
        w = self.linked(videos=1)
        w.run("2026-12-24 18:38")
        link = w.links_seen[0][1]
        for secret in ("ghs", "tok", "bot", PRIVATE, "compte", "01"):
            self.assertNotIn(secret, link.removeprefix("https://release-assets.githubusercontent.com/"))
        self.assertEqual(web.redact(f"erreur {link} fin"), "erreur <secret> fin")
        self.assertFalse(any(b"video1" in sent or b"tmp-" in sent.split(b" ")[0] for sent in w.public))

    def test_direct_upload_when_the_link_fails(self):
        w = self.linked(videos=2)
        w.link_result = "ERROR"
        self.assertEqual(w.run("2026-12-24 18:38"), 0)
        self.assertEqual((len(w.links_seen), len(w.uploads_seen), len(w.media), len(w.publish_calls)), (1, 1, 1, 1))
        self.assertEqual((w.drafts, [m[0] for m in w.messages]), ({}, ["✅"]))
        self.assertIn("Le lien n'a pas marché, envoi direct.\n", self.output.getvalue())

    def test_link_and_direct_both_fail(self):
        w = self.linked(videos=1)
        w.link_result, w.upload_modes = "ERROR", [REFUSED] * 5
        self.assertEqual(w.run("2026-12-24 17:52"), 1)
        self.assertEqual((w.publish_calls, w.drafts, len(w.messages), w.video(1)["status"]), ([], {}, 1, "planned"))

    def test_link_never_ready_is_erased_too(self):
        w = self.linked(videos=1)
        w.link_result = "IN_PROGRESS"
        self.assertEqual(w.run("2026-12-24 17:52"), 0)
        self.assertEqual((w.drafts, len(w.uploads_seen), len(w.media)), ({}, 1, 1))
        self.assertEqual([f"{when:%H:%M}" for when, _ in w.publish_calls], ["18:30"])

    def test_link_does_not_slip_after_closing_time(self):
        w = self.linked(videos=1)
        w.link_result, w.upload_modes = "IN_PROGRESS", [REFUSED] * 5
        w.run("2026-12-24 23:29")
        self.assertLess(w.time, at("2026-12-24 23:32"))
        self.assertEqual((w.publish_calls, w.drafts), ([], {}))

    def test_temporary_file_is_erased_again_later(self):
        w = self.linked(videos=2)
        w.link_asset = 3                                     # GitHub refuse les 3 essais
        w.run("2026-12-24 18:38")
        self.assertEqual((len(w.media), len(w.drafts)), (1, 1))
        w.run("2026-12-24 18:50")
        self.assertEqual(len(w.drafts), 1)                   # trop récent : peut-être un autre passage
        w.run("2026-12-24 19:08")
        self.assertEqual((len(w.media), w.drafts), (1, {}))

    def test_link_permanent_error_is_not_retried(self):
        w = self.linked(videos=1)
        w.create_modes = [(400, {"code": 190, "message": "expired"})]
        self.assertEqual(w.run("2026-12-24 18:38"), 1)
        self.assertEqual((w.containers, w.drafts, w.uploads_seen, len(w.messages)), ({}, {}, [], 1))

    def test_check_uses_the_link_and_never_publishes(self):
        w = self.linked(videos=1)
        self.assertEqual(self.check(w)[0], 0)
        self.assertEqual((len(w.links_seen), w.uploads_seen, w.media, w.drafts), (1, [], [], {}))
        self.assertIn("[OK] lien temporaire : FINISHED\n", self.output.getvalue())
        self.assertEqual(w.video(1)["status"], "planned")

    def test_check_says_when_the_link_fails(self):
        w = self.linked(videos=1)
        w.link_result = "ERROR"
        self.assertEqual(self.check(w)[0], 1)
        self.assertEqual((len(w.uploads_seen), w.media, w.drafts), (1, [], {}))
        self.assertIn("[ÉCHEC] lien temporaire refusé\n", self.output.getvalue())

    # ---------- Écritures en même temps, Telegram en panne ----------

    def test_concurrent_write_is_kept(self):
        w = World(videos=1)

        def sync_from_pc():
            state = w.state
            state["videos"].append({"id": "v2", "name": "02", "caption": "x", "asset_id": 2, "file": "f2",
                                    "status": "planned", "date": "2026-12-25"})
            w.put_state(state)
        w.before_write = sync_from_pc
        w.run("2026-12-24 18:38")
        self.assertEqual([v["status"] for v in w.state["videos"]], ["published", "planned"])

    def test_telegram_down(self):
        w = World(videos=2)
        w.telegram_down = True
        w.run("2026-12-24 18:19")
        self.assertEqual((len(w.media), w.messages), (1, []))
        w.telegram_down = False
        w.run("2026-12-24 18:38")
        self.assertEqual((len(w.media), len(w.messages)), (1, 1))

    def test_empty_stock(self):
        w = World(videos=0)
        self.evening(w, "2026-12-24")
        self.assertEqual(len(w.messages), 1)
        self.assertIn("stock vide", w.messages[0])

    # ---------- Vérification sans publier ----------

    def check(self, w):
        w.assets.setdefault(1, VAULT.seal(b"test", "file/f1"))
        api = Api("178", "tok", http=w.http)
        return check(ID, ACCOUNT, Repo("moi/depot", "ghs", VAULT, w.http), api, Messages("bot", "42", w.http),
                     FakeClock(w)), api

    def test_check_never_publishes(self):
        w = self.linked()
        code, api = self.check(w)
        self.assertEqual((code, w.publish_calls, w.messages), (0, [], []))
        self.assertEqual(w.containers["c1"]["status"], "FINISHED")
        with self.assertRaises(RuntimeError):
            api.publish("c1")

    def test_cover_is_sent(self):
        w = World(videos=2)
        state = w.state
        state["videos"][0]["thumb_offset"] = 533
        w.put_state(state)
        self.evening(w, "2026-12-24")
        self.evening(w, "2026-12-25")
        self.assertEqual([c["thumb_offset"] for c in w.containers.values()], ["533", None])

    def test_check_tries_every_waiting_video(self):
        w = self.linked(videos=2)
        self.assertEqual(self.check(w)[0], 0)
        self.assertIn(b"video1", w.containers["c1"]["bytes"])
        self.assertIn(b"video2", w.containers["c2"]["bytes"])
        self.assertEqual((w.media, w.video(1)["status"], len(w.assets)), ([], "planned", 2))

    def test_check_stops_on_wrong_account(self):
        w = World()
        w.username = "autre.compte"
        self.assertEqual(self.check(w)[0], 1)
        self.assertEqual(w.containers, {})
        self.assertIn("autre.compte", w.messages[0])   # le détail part en privé

    # ---------- Rien de privé en public ----------

    def test_nothing_private_reaches_the_public_repo(self):
        w = World(videos=2)
        w.publish_modes = [2207001]
        self.evening(w, "2026-12-24")
        self.evening(w, "2026-12-25")
        self.assertEqual(len(w.media), 2)
        self.assertGreater(len(w.public), 20)
        secrets = [PRIVATE, "compte.", "Légende", "instagram.com", "media_id"]
        for sent in w.public + list(w.files.values()) + list(w.assets.values()):
            decoded = [sent] + [base64.b64decode(x) for x in re.findall(rb'"content": "([^"]+)"', sent)]
            for text in secrets:
                self.assertFalse(any(text.encode() in d for d in decoded), text)
        self.assertIn(PRIVATE, "".join(w.messages))   # alors que Telegram, privé, donne bien les détails

    def test_crash_shows_no_data(self):
        try:
            plan.moment({"publish_at": PRIVATE}, at("2026-12-24 18:00").date())
        except ValueError as exc:
            self.assertIn(PRIVATE, str(exc))
            self.assertNotIn(PRIVATE, journal.where(exc))
            self.assertIn("plan.py", journal.where(exc))

    def test_every_log_line_is_a_fixed_sentence(self):
        folder = Path(journal.__file__).parent
        for path in folder.glob("*.py"):
            code = path.read_text(encoding="utf-8")
            if path.name != "journal.py":
                self.assertNotRegex(code, r"\bprint\(|sys\.std|logging", path.name)
            for key in re.findall(r'\b(?:log|Stop)\("([^"]*)"\)', code):
                self.assertIn(key, journal.MESSAGES)


class RedactTest(unittest.TestCase):
    def test_tokens_are_hidden(self):
        for token in ("EAA" + "b" * 180, "EAx" + "7" * 195, "123456789:" + "A" * 35, "ghs_" + "c" * 36):
            self.assertEqual(web.redact(f"erreur {token} fin"), "erreur <secret> fin")


class VaultTest(unittest.TestCase):
    def test_refuses_anything_modified(self):
        blob = VAULT.seal(b"contenu", "a")
        self.assertEqual(VAULT.open(blob, "a"), b"contenu")
        self.assertNotEqual(blob, VAULT.seal(b"contenu", "a"))
        for bad, purpose in ((blob, "b"), (blob[:-1] + bytes([blob[-1] ^ 1]), "a"), (blob[:-3], "a"), (b"", "a")):
            with self.assertRaises(VaultError):
                VAULT.open(bad, purpose)
        with self.assertRaises(VaultError):
            Vault(new_key()).open(blob, "a")
        for key in (None, "", "abc", "pas une clé"):
            with self.assertRaises(VaultError):
                Vault(key)


class PlanTest(unittest.TestCase):
    def test_natural_order(self):
        self.assertEqual(sorted(["10", "2", "01", "b", "3 fin"], key=plan.natural), ["01", "2", "3 fin", "10", "b"])

    def test_first_free_day(self):
        w = World(videos=0)
        for now, day in (("2026-12-20 12:00", "2026-12-24"), ("2026-12-24 12:00", "2026-12-24"),
                         ("2026-12-24 19:00", "2026-12-25"), ("2026-12-30 18:19", "2026-12-30")):
            self.assertEqual(plan.first_free_day(w.state, ACCOUNT, at(now)).isoformat(), day)

    def test_summer_time(self):
        self.assertEqual(plan.moment(ACCOUNT, at("2027-07-01 00:00").date()).utcoffset().total_seconds(), 7200)


if __name__ == "__main__":
    unittest.main()
