"""Deux passages en même temps (le passage normal et un passage différé) : une seule publication.

Chaque passage a sa propre horloge et des réponses plus ou moins rapides (tirées au hasard, mais toujours les mêmes
pour un même numéro). Le passage le plus « en retard » avance toujours en premier : les appels se mélangent comme en vrai."""
import datetime as dt
import random
import threading
import unittest

from planner import plan
from planner.api import Api
from planner.messages import Messages
from planner.repo import Repo
from planner.run import RUN_SECONDS, Publisher

from .fake import ACCOUNT, ID, VAULT, World, at


class SlowWorld(World):
    """Instagram met un moment à préparer un fichier."""
    processing = 0
    failures = None   # tirage au sort : l'envoi du fichier échoue 6 fois sur 10

    def rupload(self, method, path, query, headers, data):
        if self.failures and self.failures.random() < 0.6:
            self.upload_modes = ["cut"]
        answer = super().rupload(method, path, query, headers, data)
        box = self.containers[path.rsplit("/", 1)[1]]
        box.update(status="IN_PROGRESS", ready=self.time + dt.timedelta(seconds=self.processing))
        return answer

    def filled(self, box):
        box.update(status="IN_PROGRESS", ready=self.time + dt.timedelta(seconds=self.processing))

    def graph(self, method, path, query, headers, data):
        for box in self.containers.values():
            if box["status"] == "IN_PROGRESS" and "ready" in box and self.time >= box["ready"]:
                box["status"] = "FINISHED"
        return super().graph(method, path, query, headers, data)


class Runner(threading.Thread):
    """Un passage. Il ne fait un appel réseau que lorsque c'est son tour."""

    def __init__(self, world, start, rng):
        super().__init__(daemon=True)
        self.world, self.time, self.begin, self.rng = world, start, start, rng
        self.go, self.paused, self.over, self.crash = threading.Event(), threading.Event(), False, None

    def turn(self):
        self.paused.set()
        self.go.wait()
        self.go.clear()

    def run(self):
        self.turn()
        try:
            repo = Repo("moi/depot", "ghs", VAULT, self.http)
            api = Api("178", "tok", allow_publish=True, http=self.http)
            self.code = Publisher(ID, ACCOUNT, repo, api, Messages("bot", "42", self.http), self).run()
        except BaseException as exc:
            self.crash = exc
        self.over = True
        self.paused.set()

    def http(self, method, url, *args, **kwargs):
        slow = 6 if url.endswith("media_publish") or "rupload" in url else 1.5
        self.time += dt.timedelta(seconds=self.rng.uniform(0.1, slow))      # la demande arrive
        self.turn()
        self.world.time = self.time
        answer = self.world.http(method, url, *args, **kwargs)
        self.time += dt.timedelta(seconds=self.rng.uniform(0.1, slow))      # la réponse revient
        self.turn()
        return answer

    # ---------- Horloge de ce passage ----------

    def now(self):
        return self.time.astimezone(plan.PARIS)

    def sleep(self, seconds):
        self.time += dt.timedelta(seconds=max(0, seconds))
        self.turn()

    def left(self):
        return RUN_SECONDS - (self.time - self.begin).total_seconds()


def race(world, starts, rng):
    runners = [Runner(world, start, rng) for start in starts]
    for runner in runners:
        runner.start()
        runner.paused.wait()
    while waiting := [r for r in runners if not r.over]:
        runner = min(waiting, key=lambda r: r.time)
        runner.paused.clear()
        runner.go.set()
        runner.paused.wait()
    for runner in runners:
        if runner.crash:
            raise runner.crash


class RaceTest(unittest.TestCase):
    def play(self, first, gap, seed, processing, failures=None, link=False):
        """Deux passages à `gap` secondes d'écart, puis un autre plus tard le même soir, puis le lendemain."""
        world = SlowWorld(videos=3)
        world.processing, world.failures, world.link_works = processing, failures, link
        start = at(f"2026-12-24 {first}")
        race(world, [start, start + dt.timedelta(seconds=gap)], random.Random(seed))
        self.assertLessEqual(len(world.media), 1, "deux publications pendant la course")
        world.processing, world.failures = 0, None
        world.run("2026-12-24 22:08")
        self.assertEqual(len(world.media), 1, "une seule publication ce soir-là")
        world.run("2026-12-25 18:38")
        self.assertEqual([m["caption"][:9] for m in reversed(world.media)], ["Légende 1", "Légende 2"])
        self.assertEqual(world.drafts, {}, "un fichier temporaire est resté")
        self.assertEqual(bool(world.links_seen), link)

    def many(self, first, gaps, tries, processing=(0, 20, 45), failing=False, link=False):
        rng = random.Random(first)
        for number in range(tries):
            gap, wait = rng.uniform(*gaps), rng.choice(processing)
            with self.subTest(start=first, gap=round(gap, 1), seed=number, processing=wait):
                self.play(first, gap, number, wait, random.Random(number) if failing else None, link)

    def test_both_wait_for_the_exact_hour(self):
        self.many("17:50", (0, 300), 150)

    def test_second_arrives_at_the_exact_hour(self):
        self.many("18:20", (585, 615), 150)

    def test_both_are_late(self):
        self.many("19:08", (0, 90), 300)

    def test_with_the_temporary_link(self):
        """Deux passages, deux liens : une seule publication, et aucun fichier temporaire ne reste."""
        self.many("17:50", (0, 300), 100, link=True)
        self.many("18:20", (585, 615), 100, link=True)
        self.many("19:08", (0, 120), 300, link=True)

    def test_every_evening_of_delayed_runs(self):
        """Ce qui se passe maintenant chaque soir : le passage de 17:50 attend l'heure, celui de 18:20 aussi, et un passage normal
        en retard peut tomber au même moment."""
        for seed in range(150):
            rng = random.Random(seed)
            with self.subTest(seed=seed):
                world = SlowWorld(videos=3)
                world.processing, world.failures = rng.choice((0, 20, 45)), random.Random(seed) if seed % 3 == 0 else None
                world.link_works = seed % 2 == 0
                starts = [at("2026-12-24 17:50"), at("2026-12-24 18:20"), at("2026-12-24 18:29")]
                race(world, [s + dt.timedelta(seconds=rng.uniform(0, 90)) for s in starts], rng)
                self.assertLessEqual(len(world.media), 1, "deux publications pendant la course")
                self.assertLessEqual(len(world.publish_calls), 1)
                world.processing, world.failures = 0, None
                world.run("2026-12-24 19:15")
                world.run("2026-12-24 21:00")
                self.assertEqual(len(world.media), 1, "une seule publication ce soir-là")

    def test_uploads_that_fail_and_start_again(self):
        """Les nouveaux essais allongent la préparation : l'autre passage a le temps de publier entre-temps."""
        self.many("18:22", (0, 400), 200, failing=True)
        self.many("19:08", (0, 400), 200, failing=True)


if __name__ == "__main__":
    unittest.main()
