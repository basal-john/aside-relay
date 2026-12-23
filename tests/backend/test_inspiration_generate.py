"""Ideas become cards only when a live source proves the work and the text is fit for a phone screen."""
import json
from unittest.mock import patch

from tests.backend import support

import httpx

import config
import home_vetting
import inspiration_generate as generate
import inspiration_verify as verify

ESSAY = "https://example.com/essay"
PAGE = "<html><head><title>{title} | Example</title></head><body><p>By {creator}</p><p>" + "word " * 700 + "</p></body></html>"
REAL_PUBLIC = verify._public
HISTORY = {"started": [], "skipped": [], "suggested": ["Known Essay"], "full": ["Full Show"], "prompts": []}


def web(routes):
    """A client that answers only the listed addresses. Everything else is a dead link."""
    def handle(request):
        for prefix, reply in routes.items():
            if str(request.url).startswith(prefix):
                return reply if isinstance(reply, httpx.Response) else httpx.Response(200, **(
                    {"json": reply} if isinstance(reply, dict) else {"html": reply}))
        return httpx.Response(404)
    return httpx.Client(transport=httpx.MockTransport(handle), follow_redirects=True)


class VerifyTests(support.IsolatedBackendTest):
    def setUp(self):
        super().setUp()
        self.public = self.enterContext(patch.object(verify, "_public", side_effect=lambda url: url.startswith("https://example.com")))

    def article(self, title="The Quiet Machine", creator="Ada Example", page=None, urls=(ESSAY,)):
        page = PAGE.format(title="The Quiet Machine", creator="Ada Example") if page is None else page
        return verify.verify(web({ESSAY: page}), "article", title, creator, list(urls))

    def test_article_needs_its_title_author_and_a_live_page(self):
        self.assertEqual(self.article()["link"], ESSAY)
        self.assertEqual(self.article()["source"], "example.com")
        self.assertIsNone(self.article(title="The Invented Machine"), "fake title")
        self.assertIsNone(self.article(creator="Bob Nobody"), "wrong author")
        self.assertIsNone(self.article(urls=["https://example.com/gone"]), "dead link")
        self.assertIsNone(self.article(urls=[]), "the model's claim alone proves nothing")
        self.assertIsNone(self.article(page="<title>The Quiet Machine</title> By Ada Example"), "stub page")
        paywalled = "<html><head><title>The Quiet Machine</title></head><body><p>By Ada Example</p><article><p>Subscribe to continue reading. " + "word " * 700 + "</p></article></body></html>"
        self.assertIsNone(self.article(page=paywalled), "paywalled page")
        with_bio = "<html><head><title>The Quiet Machine</title></head><body><p>Author bio text.</p><article><p>By Ada Example. Real essay opening. " + "word " * 700 + "</p></article></body></html>"
        self.assertTrue(self.article(page=with_bio)["about"].startswith("By Ada Example. Real essay opening."))

    def test_article_never_follows_a_redirect_to_a_private_address(self):
        page = httpx.Response(302, headers={"location": "http://127.0.0.1/"})
        self.assertIsNone(self.article(page=page))

    def test_podcast_book_and_video_need_a_matching_live_listing(self):
        show, book, clip = "https://podcasts.apple.com/x", "https://openlibrary.org/works/OL1W", "https://www.youtube.com/"
        results = {"results": [{"trackViewUrl": show, "trackName": "The Quiet Machine", "collectionName": "Example Hour",
                                "trackTimeMillis": 1_800_000, "description": "About"}]}
        docs = {"docs": [{"key": "/works/OL1W", "title": "The Quiet Machine", "author_name": ["Ada Example"]}]}
        video = {"videoRenderer": {"videoId": "abcdefghijk", "lengthText": {"simpleText": "12:30"}, "title": {"simpleText": "The Quiet Machine"}}}
        site = {
            "https://itunes.apple.com/": results, show: "page", "https://openlibrary.org/search.json": docs, book + ".json": {"description": "About"},
            book: "page", clip + "results": f"<script>var ytInitialData = {json.dumps(video)};</script>",
            clip + "oembed": {"title": "The Quiet Machine", "author_name": "Ada Example"},
        }
        cases = (("podcast", "Example Hour", "30 min", show), ("book", "Ada Example", "Book", book), ("video", "Ada Example", "12 min", clip + "oembed"))
        for kind, creator, duration, live in cases:
            with self.subTest(kind=kind):
                self.assertEqual(verify.verify(web(site), kind, "The Quiet Machine", creator)["duration"], duration)
                self.assertIsNone(verify.verify(web(site), kind, "The Invented Machine", creator))
                self.assertIsNone(verify.verify(web(site), kind, "The Quiet Machine", "Bob Nobody"))
                self.assertIsNone(verify.verify(web({key: value for key, value in site.items() if key != live}), kind, "The Quiet Machine", creator))
                self.assertIsNone(verify.verify(web({}), kind, "The Quiet Machine", creator))

    def test_a_video_about_a_work_is_not_the_work(self):
        self.assertFalse(verify.same_title("The Quiet Machine", "The Quiet Machine summary and review"))
        self.assertFalse(verify.same_creator("Ada Example", "Ada Other"))

    def test_private_addresses_are_refused(self):
        for url in ("http://example.com/", "https://localhost/", "https://127.0.0.1/", "https://example.com:8443/"):
            with self.subTest(url=url):
                self.assertFalse(REAL_PUBLIC(url))


class MakeCardsTests(support.IsolatedBackendTest):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.multiple(config, VET_PROJECT="fixture-project", VET_ENABLED=True, INSPIRATION_MODEL="primary", VET_MODEL="backup"))
        self.enterContext(patch.object(home_vetting, "_fetch_vertex_token", return_value="fixture-token"))
        self.post = self.enterContext(patch.object(home_vetting.httpx, "post", side_effect=self.vertex))
        self.enterContext(patch.object(verify, "_public", return_value=True))
        self.enterContext(patch.object(verify, "client", side_effect=lambda: web({ESSAY: PAGE.format(title="The Quiet Machine", creator="Ada Example")})))
        self.calls, self.sent, self.edits, self.marks, self.broken = [], [], {}, {}, ()

    def vertex(self, url, **request):
        body = request["json"]
        self.sent.append((url, body))
        if url.split("/")[-1].split(":")[0] in self.broken:
            return httpx.Response(503)
        data = json.loads(body["contents"][0]["parts"][0]["text"])
        if "slots" in data:
            answer = [
                {"slot": 1, "evidence": "PRIVATE", "insight": "i", "title": "", "kind": "article",
                 "works": [{"title": "The Invented Machine", "creator": "Ada Example"}, {"title": "The Quiet Machine", "creator": "Ada Example"}]},
                {"slot": 2, "evidence": "PRIVATE", "insight": "i", "title": "", "kind": "article", "works": [{"title": "Fake Essay", "creator": "Bob Nobody"}]},
                {"slot": 3, "evidence": getattr(self, "quote", "PRIVATE"), "insight": "i", "title": "A fence with a reason", "kind": "none", "works": []},
                {"slot": 4, "evidence": "PRIVATE", "insight": "i", "title": "", "kind": "article", "works": [{"title": "Known Essay", "creator": "Ada Example"}]},
            ]
        elif "works" in data:
            return self.reply("\n".join(f"{work['number']}. {ESSAY}" for work in data["works"]))
        elif "cards" in data:
            answer = [{"id": row["id"], "accurate": True, "domainFit": True, "grounded": True, "private": False, "fresh": 4, "useful": 4, "warm": 4, **self.marks} for row in data["cards"]]
        else:
            answer = [{"id": idea["id"], "keep": True, "title": idea["title"], "detail": "A plain fact.", "reason": "It fits this week.",
                       "prompt": "Ask me first.", **self.edits} for idea in data["ideas"]]
        return self.reply(json.dumps(answer))

    @staticmethod
    def reply(text):
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": text}]}, "finishReason": "STOP"}],
                                         "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5, "thoughtsTokenCount": 2}})

    def make(self):
        slots = [{"slot": n, "domain": "history", "modality": "understand" if n == 3 else "read", "basis": "gap"} for n in range(1, 5)]
        return generate.make_cards({"chats": [], "notes": []}, slots, HISTORY, lambda *args, **kw: self.calls.append((args, kw)))

    def test_only_proven_works_become_cards_and_search_sees_only_public_titles(self):
        cards, _ = self.make()
        self.assertEqual([card["title"] for card in cards], ["The Quiet Machine", "A fence with a reason"])
        self.assertEqual((cards[0]["link"], cards[0]["creator"]), (ESSAY, "Ada Example"))
        self.assertNotIn("link", cards[1])
        self.assertNotIn("PRIVATE", json.dumps(cards))
        search = [body for _, body in self.sent if "tools" in body]
        self.assertEqual(len(search), 1)
        self.assertNotIn("PRIVATE", json.dumps(search))
        self.assertEqual(sum(kw.get("started", False) for _, kw in self.calls), 4)
        self.assertIn(((10, 7), {}), self.calls)

    def test_weak_private_or_unsafe_text_is_dropped(self):
        name = next(iter(sorted(generate.user_profile.family_names(), key=len, reverse=True)))
        for edit in ({"keep": False}, {"reason": f"Good for {name}."}, {"reason": "You seem anxious this week."},
                     {"prompt": "Mail me at someone@example.com"}, {"detail": ""}, {"detail": "x" * 300}):
            with self.subTest(edit=edit):
                self.edits = edit
                cards, rejected = self.make()
                self.assertEqual(cards, [])
                self.assertEqual(len(rejected), 2)

    def test_a_second_model_drops_wrong_stale_or_private_cards(self):
        self.make()
        self.assertIn("/backup:", self.sent[-1][0], "the editor is not the writer")
        self.assertIn('"domain": "History"', self.sent[-1][1]["contents"][0]["parts"][0]["text"])
        for marks in ({"accurate": False}, {"domainFit": False}, {"grounded": False}, {"private": True}, {"fresh": 2}, {"fresh": 3, "useful": 3, "warm": 3}, {"warm": None}, {"id": 99}):
            with self.subTest(marks=marks):
                self.marks = marks
                cards, rejected = self.make()
                self.assertEqual(cards, [])
                self.assertIn("A fence with a reason", rejected)

    def test_the_editor_can_correct_an_overstated_detail(self):
        self.marks = {"accurate": False, "fix": "A modest fact."}
        self.assertEqual({card["detail"] for card in self.make()[0]}, {"A modest fact."})
        self.marks = {"grounded": False, "reasonFix": "It is a good story."}
        self.assertEqual({card["reason"] for card in self.make()[0]}, {"It is a good story."})
        self.marks = {"accurate": False, "fix": "You seem anxious this week."}
        self.assertEqual(self.make()[0], [])

    def test_only_literal_words_count_as_evidence(self):
        slot = [{"slot": 3, "domain": "history", "modality": "understand", "basis": "gap"}]
        for said, kept in (("a PRIVATE note", ""), ("I baked rye bread with my new oven", "baked rye bread with")):
            self.quote = "baked rye bread with"
            idea, = generate._ideas(lambda *_, **__: None, {"chats": [{"said": [said]}], "notes": []}, slot, HISTORY)
            self.assertEqual(idea["evidence"], kept)

    def test_ideas_limit_books_to_one_per_batch(self):
        slots = [{"slot": 1, "domain": "history", "modality": "read", "basis": "gap"},
                 {"slot": 2, "domain": "science", "modality": "read", "basis": "surprise"}]
        rows = [
            {"slot": 1, "evidence": "", "insight": "i", "title": "", "kind": "book", "works": [{"title": "Book One", "creator": "Ada Example"}]},
            {"slot": 2, "evidence": "", "insight": "i", "title": "", "kind": "book", "works": [{"title": "Book Two", "creator": "Ada Example"}]},
        ]
        with patch.object(generate, "_ask", return_value=(rows, {})):
            ideas = generate._ideas(lambda *_, **__: None, {"chats": [], "notes": []}, slots, HISTORY)
        self.assertEqual([idea["slot"] for idea in ideas], [1])

    def test_a_show_with_enough_cards_is_not_used_again(self):
        with patch.dict(HISTORY, {"full": ["Ada Example"]}):
            self.assertEqual([card["title"] for card in self.make()[0]], ["A fence with a reason"])

    def test_fallback_model_and_failed_search(self):
        self.broken = ("primary",)
        self.assertEqual(len(self.make()[0]), 2)
        self.broken = ("primary", "backup")
        with self.assertRaises(home_vetting.VettingError):
            self.make()


class EvidenceTests(support.IsolatedBackendTest):
    def test_only_the_users_own_personal_words_are_kept(self):
        def said(text):
            return generate._own_words({"content": [{"type": "text", "text": text}, {"type": "image", "data": "x"}]})
        self.assertEqual(said("Why do sourdough loaves split?"), "Why do sourdough loaves split?")
        self.assertEqual(said("Ask me.\n\n" + generate.STARTED_MARK + " Just talk.)"), "")
        self.assertEqual(said("Start this personal task for 2026-12-21."), "")
        self.assertEqual(said("x " * 1000), "")
        self.assertEqual(said("Check my credit card bill"), "")
        self.assertEqual(said("My insurance policy number is 12345"), "")
        self.assertEqual(said("Why is the sky blue? One short sentence, no tools."), "")
        self.assertEqual(said("In one short line, how long is a pretend canoe?"), "")
        self.assertEqual(said("Just the filename"), "")
        self.assertEqual(said("Move the Jira ticket to the next sprint"), "")
        self.assertNotIn("someone@", said("Bread notes for someone@example.com"))
