"""The ready pool: a new card per open, one refill at a time, and no clock."""
import asyncio
from collections import Counter
import datetime as dt
import json
import multiprocessing
import time
from unittest.mock import AsyncMock, patch

from tests.backend import support

import config
import home_proactive
import inspiration_generate
import inspiration_pool as pool
import home_vetting

NOW = dt.datetime(2026, 12, 21, 23, 50).timestamp()
STAMP = "2026-12-21T10:00:00+00:00"


def card(title, domain="History", modality="read"):
    return home_proactive.parse_card({
        "title": title, "detail": "One surprising thing.", "domain": domain, "modality": modality, "reason": "It fits a quiet evening.",
        "prompt": "Ask me what I would guess first.", "generatedAt": STAMP,
        **({"creator": "Test Author", "source": "example.com", "link": "https://example.com/essay"} if modality in home_proactive.LINKED else {}),
    })


def _open_many(path, worker, results):
    config.HOME_PROACTIVE_FILE = path
    results.put([pool.open_card(f"open-{worker}", NOW + worker / 10)["card"]["title"]])


class PoolCase(support.IsolatedBackendTest):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.multiple(config, HOME_PROACTIVE_FILE=self.root / "state/home-proactive.json",
                                         VET_ENABLED=True, VET_PROJECT="fixture-project"))
        self.gather = self.enterContext(patch.object(inspiration_generate, "gather", new=AsyncMock(return_value={"chats": [], "notes": ["x"]})))
        self.batches = 0
        self.make = self.enterContext(patch.object(inspiration_generate, "make_cards", side_effect=self.batch))
        self.addAsyncCleanup(pool.close)

    def batch(self, _evidence, slots, _history, count_call):
        self.batches += 1
        count_call(started=True)
        return [card(f"Idea {self.batches} {slot['slot']}", slot["domain"].capitalize(), slot["modality"]) for slot in slots], []

    def fill(self, *cards):
        self.assertEqual(pool._settle(list(cards), [], None), len(cards))

    def title(self, open_id, now=NOW):
        shown = pool.open_card(open_id, now)["card"]
        return shown and shown["title"]

    def start(self, title):
        picked = {"scope": "personal", "title": title}
        home_proactive.claim_card(picked)
        home_proactive.confirm_card(picked)

    def state(self):
        return json.loads(pool._path().read_text())


class RotationTests(PoolCase):
    def test_every_open_shows_another_card_and_the_same_open_keeps_its_card(self):
        self.fill(*(card(f"Card {n}") for n in range(4)))
        first = self.title("open-one")
        self.assertEqual([self.title("open-one", NOW + s) for s in (1, 60, 90_000)], [first] * 3, "polling and midnight change nothing")
        others = [self.title(f"open-{n}", NOW + 100_000 + n * 10) for n in range(3)]
        self.assertEqual(len({first, *others}), 4)

    def test_started_card_never_returns_on_any_device(self):
        self.fill(*(card(f"Card {n}") for n in range(3)))
        first = self.title("phone-open")
        self.start(first)
        self.assertNotEqual(self.title("phone-open", NOW + 1), first, "the open that started it moves on")
        year = [self.title(f"laptop-{n}", NOW + n * 30 * 86_400) for n in range(1, 13)]
        self.assertNotIn(first, year)
        self.fill(card("Card new"))
        self.assertEqual(pool._settle([card(first)], [], None), 0, "a started title cannot be made again")

    def test_failed_start_puts_its_card_first_again(self):
        self.fill(*(card(f"Card {n}") for n in range(4)))
        picked = {"scope": "personal", "title": self.title("open-one")}
        claim = home_proactive.claim_card(picked)
        self.assertNotEqual(self.title("open-two", NOW + 10), picked["title"])
        home_proactive.release_card(picked, claim)
        self.assertEqual(self.title("open-three", NOW + 20), picked["title"])
        self.assertNotEqual(self.title("open-four", NOW + 30), picked["title"])

    def test_double_tap_and_two_devices_at_once_share_one_card(self):
        self.fill(*(card(f"Card {n}") for n in range(4)))
        self.assertEqual(self.title("open-one"), self.title("open-two", NOW + 1))
        self.assertNotEqual(self.title("open-one"), self.title("open-three", NOW + 5))

    def test_concurrent_processes_agree_and_lose_nothing(self):
        self.fill(*(card(f"Card {n}") for n in range(4)))
        spawn = multiprocessing.get_context("spawn")
        results = spawn.Queue()
        workers = [spawn.Process(target=_open_many, args=(config.HOME_PROACTIVE_FILE, n, results)) for n in range(4)]
        for worker in workers:
            worker.start()
        shown = [results.get(timeout=60)[0] for _ in workers]
        for worker in workers:
            worker.join(60)
        self.assertEqual(len(set(shown)), 1)
        self.assertEqual((len(self.state()["opens"]), self.state()["seq"]), (4, 1))

    def test_skipped_card_returns_at_most_once_and_much_later(self):
        week = pool.RETURN_AFTER_SEC
        with patch.object(pool, "RETURN_GAP", 3):
            self.fill(card("Skipped"))
            self.assertEqual(self.title("open-0"), "Skipped")
            self.fill(*(card(f"Card {n}") for n in range(8)))
            shown = [self.title(f"early-{n}", NOW + 10 + n * 10) for n in range(4)]
            self.assertNotIn("Skipped", shown)
            shown = [self.title(f"later-{n}", NOW + week + n * 10) for n in range(20)]
        self.assertNotIn("Skipped", shown[:4], "unseen cards come first")
        counts = Counter(shown[:-10])
        self.assertLessEqual(max(card_["shows"] for card_ in self.state()["cards"]), 2)
        self.assertEqual(counts["Skipped"], 1)

    def test_neighbours_differ_in_subject_and_form(self):
        self.fill(*(card(f"{domain} {modality} {n}", domain, modality) for domain in ("History", "Science", "Psychology")
                    for modality in ("read", "watch", "understand") for n in range(2)))
        shown = [pool.open_card(f"open-{n}", NOW + n * 10)["card"] for n in range(18)]
        self.assertTrue(all(a["domain"] != b["domain"] for a, b in zip(shown, shown[1:])))
        self.assertFalse(any(len({c["modality"] for c in shown[n:n + 3]}) == 1 for n in range(16)))

    def test_plan_balances_subjects_and_forms_over_time(self):
        slots = pool.plan({"served": [], "cards": []}, 100)
        domains, forms = Counter(s["domain"] for s in slots), Counter(s["modality"] for s in slots)
        self.assertEqual(set(domains), set(pool.DOMAINS))
        self.assertLessEqual(max(domains.values()), 15)
        self.assertEqual(set(forms), set(pool.MODALITY_WEIGHTS))
        self.assertLessEqual(forms["do"], 10)
        self.assertTrue(all(s["domain"] in pool.DO_DOMAINS for s in slots if s["modality"] == "do"))
        stocked = {"served": [{"domain": "History", "modality": "read"}] * 9,
                   "cards": [{**card("Filled", "Personal growth", "watch"), "shows": 0}] * 9}
        planned = {(s["domain"], s["modality"]) for s in pool.plan(stocked, 5)}
        self.assertNotIn(("history", "read"), planned)
        self.assertNotIn(("personal growth", "watch"), planned)

    def test_damaged_pool_is_set_aside(self):
        self.fill(card("Card"))
        for damaged in (b"\xff{", b"[]", b"[" * 100_000):
            pool._path().write_bytes(damaged)
            with self.assertLogs(pool.log, "ERROR"):
                self.assertIsNone(self.title("open-one"))
            self.assertEqual(pool._path().with_name(pool.POOL_FILE + ".corrupt").read_bytes(), damaged)


class RefillTests(PoolCase):
    async def settle(self):
        await asyncio.gather(*pool._tasks)

    async def test_missing_pool_answers_at_once_and_fills_itself(self):
        self.assertIsNone(self.title("open-one"))
        self.assertTrue(pool.kick(0))
        self.assertTrue(pool.kick(0), "a second open joins the running refill")
        await self.settle()
        self.assertGreaterEqual(len(pool._fresh(self.state(), [])), pool.TARGET)
        self.assertEqual(self.batches, 3)
        self.assertIsNotNone(self.title("open-one"))
        self.assertFalse(pool.kick(), "a full pool asks for nothing")
        domains = Counter(row["domain"] for row in self.state()["cards"])
        self.assertLessEqual(max(domains.values()), 5)
        self.assertIn("Politics", domains)
        self.assertIn("do", {row["modality"] for row in self.state()["cards"]})

    async def test_low_pool_refills_before_it_is_empty(self):
        self.fill(*(card(f"Card {n}") for n in range(pool.LOW_WATER)))
        self.assertFalse(pool.kick())
        opened = pool.open_card("open-one")
        self.assertTrue(pool.kick(opened["fresh"]))
        await self.settle()
        self.assertEqual(self.batches, 2)

    async def test_failure_keeps_the_last_card_backs_off_and_recovers(self):
        self.fill(card("Last good"))
        self.assertEqual(self.title("open-one"), "Last good")
        self.make.side_effect = RuntimeError("private words")
        with self.assertLogs(pool.log, "WARNING") as logs:
            pool.kick()
            await self.settle()
            self.assertEqual(self.title("open-two", NOW + 10), "Last good")
        self.assertNotIn("private words", "".join(logs.output))
        self.assertFalse(pool.kick(), "waits before the next try")
        health = pool.health()
        self.assertEqual((health["ok"], health["state"], health["lastError"]), (False, "failing", "RuntimeError"))
        self.make.side_effect = self.batch
        with patch.object(pool.time, "time", return_value=time.time() + pool.BACKOFF_SEC + 1):
            self.assertTrue(pool.kick())
            await self.settle()
        self.assertEqual((pool.health()["ok"], pool.health()["failures"]), (True, 0))

    async def test_repeated_failures_wait_longer_up_to_a_limit(self):
        waits = []
        for _ in range(9):
            with self.assertLogs(pool.log, "WARNING"):
                pool._settle([], [], "offline")
            waits.append(self.state()["refill"]["notBefore"] - self.state()["refill"]["lastErrorAt"])
        self.assertEqual(waits[:3], [60, 120, 240])
        self.assertEqual(waits[-1], pool.MAX_BACKOFF_SEC)

    async def test_daily_ceiling_stops_and_is_logged_once(self):
        self.enterContext(patch.object(pool, "LOW_WATER", 50))
        with patch.object(config, "INSPIRATION_DAILY_CALLS", 1), self.assertLogs(pool.log, "WARNING") as logs:
            pool.kick()
            await self.settle()
            self.assertEqual(self.batches, 1)
            self.assertFalse(pool.kick(0))
        self.assertEqual(sum("ceiling" in line for line in logs.output), 1)
        with patch.object(config, "INSPIRATION_DAILY_CALLS", 1), patch.object(pool.time, "time", return_value=time.time() + 86_400):
            self.assertTrue(pool.kick(0))
            await self.settle()

    async def test_only_one_process_refills(self):
        with home_proactive._cache_lock(pool._path().with_suffix(".refill")):
            await pool.refill()
        self.make.assert_not_called()

    async def test_rejected_ideas_are_not_thought_up_again(self):
        pool._settle([card("Kept")], ["Turned down"], None)
        history = pool._history(self.state(), [{"title": "Started"}])
        self.assertLessEqual({"Kept", "Turned down", "Started"}, set(history["suggested"]))

    async def test_model_off_never_generates(self):
        with patch.object(config, "VET_ENABLED", False):
            self.assertFalse(pool.kick(0))
            self.assertEqual(pool.health(), {"ok": True, "state": "off"})


class EndpointTests(PoolCase):
    URL = "/api/home-snapshot/inspiration/open"

    async def test_open_returns_only_public_fields_and_reports_health(self):
        self.fill(*(card(f"Card {n}") for n in range(pool.LOW_WATER + 1)))
        async with support.api_client() as client:
            response = await client.post(self.URL, json={"open": "open-one-id"})
            again = await client.post(self.URL, json={"open": "open-one-id"})
            for body in ({}, {"open": 7}, {"open": "short"}, {"open": "x" * 65}):
                self.assertEqual((await client.post(self.URL, json=body)).status_code, 400)
            health = (await client.get("/api/health")).json()
            del client.headers["Authorization"]
            self.assertIn((await client.post(self.URL, json={"open": "open-one-id"})).status_code, (401, 403))
        self.assertEqual(response.headers["cache-control"], "private, no-store")
        data = response.json()
        self.assertEqual(data, again.json())
        self.assertEqual((data["usedInspirations"], data["preparing"]), ([], False))
        self.assertEqual(set(data["inspiration"]), {"id", "title", "detail", "domain", "reason", "prompt", "creator", "source", "link",
                                                     "modality", "generatedAt"})
        self.assertEqual((health["ok"], health["inspiration"]["state"]), (True, "ready"))
        self.assertNotIn("Card", json.dumps(health["inspiration"]))

    async def test_open_is_unavailable_when_the_disk_is(self):
        async with support.api_client() as client:
            with patch.object(pool, "open_card", side_effect=OSError("disk full")), self.assertLogs("aside-relay", "ERROR"):
                self.assertEqual((await client.post(self.URL, json={"open": "open-one-id"})).status_code, 503)


class CardTests(support.IsolatedBackendTest):
    def test_cards_need_safe_text_and_a_checked_link(self):
        good = card("Card")
        self.assertEqual(home_proactive.parse_card(good), good)
        for bad in ({"link": None}, {"link": "http://example.com"}, {"link": "javascript:alert(1)"}, {"modality": "dance"}, {"title": "?!"},
                    {"reason": ""}, {"prompt": "Write to someone@example.com"}, {"generatedAt": "2026-12-21"}):
            with self.subTest(bad=bad), self.assertRaises(home_vetting.VettingError):
                home_proactive.parse_card({**good, **bad})
        self.assertNotIn("link", card("Card", modality="understand"))
