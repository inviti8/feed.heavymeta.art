"""Builder tests against hand-made GitHub API responses (no network)."""
import io
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import build  # noqa: E402
import moderate  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent.parent
SHA_A = "a" * 40
SHA_B = "b" * 40
T1 = datetime(2026, 12, 21, 19, 0, tzinfo=timezone.utc)
T2 = datetime(2026, 12, 22, 19, 0, tzinfo=timezone.utc)


def jpeg(size=(1200, 675), colour=(200, 60, 60)) -> bytes:
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", size, colour).save(out, "JPEG")
    return out.getvalue()


class FakeGitHub:
    """Answers the calls build.py makes, from a list of described repositories."""

    def __init__(self):
        self.repos = []
        self.files = {}     # (full_name, path) -> bytes
        self.commits = {}   # full_name -> sha
        self.log = []
        self.incomplete = False

    def add(self, full, repo_id, owner_id, feed="auto", cover=b"auto", scene=True,
            pages=True, sha=SHA_A, **feed_fields):
        owner, name = full.split("/")
        self.repos.append({
            "id": repo_id, "full_name": full, "name": name, "default_branch": "main",
            "has_pages": pages, "private": False, "archived": False, "disabled": False,
            "owner": {"login": owner, "id": owner_id},
        })
        self.commits[full] = sha
        if feed == "auto":
            feed = {"generator": "inkternity", "version": 1, "repo": full, "title": "A canvas",
                    "cover": "cover.jpg", "mature": False, "published": "2026-12-21T18:04:00Z"}
            feed.update(feed_fields)
            feed = json.dumps(feed).encode()
        if feed is not None:
            self.files[(full, "feed.json")] = feed
        if scene:
            self.files[(full, "scene.json")] = b"{}"
        if cover is not None:
            self.files[(full, "cover.jpg")] = jpeg() if cover == b"auto" else cover

    def _full(self, path):
        parts = path.split("/")
        return f"{parts[1]}/{parts[2]}"

    def json(self, path, max_bytes=0):
        self.log.append(path)
        if path.startswith("search/repositories"):
            return {"incomplete_results": self.incomplete, "items": self.repos if "page=1" in path else []}
        if "/git/trees/" in path:
            full = self._full(path)
            return {"tree": [{"path": p, "type": "blob", "size": len(data)}
                             for (f, p), data in self.files.items() if f == full]}
        raise AssertionError(path)

    def text(self, path, accept):
        self.log.append(path)
        return self.commits[self._full(path)]

    def raw(self, path, max_bytes):
        self.log.append(path)
        full = self._full(path)
        name = path.split("/contents/", 1)[1].split("?")[0]
        data = self.files[(full, name)]
        if len(data) > max_bytes:
            raise build.Skip("too large")
        return data


class BuildCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.mod = self.tmp / "moderation"
        self.mod.mkdir()
        self.out = self.tmp / "_site"
        self.index = self.tmp / "data" / "index.json"
        self.gh = FakeGitHub()

    def run_build(self, now=T1, cache=False):
        return build.build(self.gh, self.out, self.mod, ROOT / "site", self.index,
                           cache_dir=self.tmp / "cache" if cache else None, now=now,
                           log=lambda *_: None)

    def listed(self):
        return [c["repo"] for c in json.loads((self.out / "feed.json").read_text("utf-8"))["canvases"]]

    def test_valid_canvas_is_listed(self):
        self.gh.add("Mira/Tide-Pool", 10, 500, title="Tide pool", description="A small sea.")
        self.run_build()
        feed = json.loads((self.out / "feed.json").read_text("utf-8"))
        canvas = feed["canvases"][0]
        self.assertEqual(canvas["title"], "Tide pool")
        self.assertEqual(canvas["url"], "https://mira.github.io/Tide-Pool/")
        self.assertEqual(canvas["first_listed"], "2026-12-21T19:00:00Z")
        cover = self.out / "covers" / f"10-{SHA_A[:10]}.jpg"
        from PIL import Image
        with Image.open(cover) as image:
            self.assertEqual(image.size, (600, 338))
        page = (self.out / "index.html").read_text("utf-8")
        self.assertIn("Tide pool", page)
        self.assertIn("canvas=Mira%2FTide-Pool", page)
        self.assertNotIn("{{", page)
        self.assertIn("<title>Tide pool</title>", (self.out / "feed.xml").read_text("utf-8"))
        record = json.loads(self.index.read_text("utf-8"))[0]
        self.assertEqual(record, {"repo": "Mira/Tide-Pool", "account_id": 500,
                                  "first_listed": "2026-12-21T19:00:00Z", "last_commit": SHA_A,
                                  "last_changed": "2026-12-21T19:00:00Z"})

    def test_invalid_repositories_are_skipped(self):
        self.gh.add("a/ok", 1, 1)
        self.gh.add("a/no-feed", 2, 1, feed=None)
        self.gh.add("a/bad-json", 3, 1, feed=b"{nope")
        self.gh.add("a/too-big", 4, 1, feed=b" " * 9000)
        self.gh.add("a/wrong-generator", 5, 1, generator="other")
        self.gh.add("a/copied", 6, 1, repo="someone/original")
        self.gh.add("a/no-scene", 7, 1, scene=False)
        self.gh.add("a/no-pages", 8, 1, pages=False)
        self.gh.add("a/no-title", 9, 1, title="  ")
        self.gh.add("a/array", 11, 1, feed=b"[]")
        self.gh.add("a/v2", 12, 1, version=2)
        self.run_build()
        self.assertEqual(self.listed(), ["a/ok"])

    def test_blocked_is_dropped_before_any_fetch(self):
        self.gh.add("bad/one", 1, 66)
        self.gh.add("fine/Blocked-Canvas", 2, 7)
        self.gh.add("fine/other", 3, 7)
        (self.mod / "blocked-accounts.txt").write_text("# list\n66  # bad - spam\n", "utf-8")
        (self.mod / "blocked-repos.txt").write_text("fine/blocked-canvas reason without a hash\n", "utf-8")
        self.run_build()
        self.assertEqual(self.listed(), ["fine/other"])
        touched = [p for p in self.gh.log if "bad/one" in p or "Blocked-Canvas" in p]
        self.assertEqual(touched, [])

    def test_artist_strings_are_escaped_and_cleaned(self):
        rlo = chr(0x202E)
        self.gh.add("a/x", 1, 1, title=f'<script>alert(1)</script>\n"q"{rlo}', description="<img src=x onerror=1>" + "d" * 400)
        self.run_build()
        page = (self.out / "index.html").read_text("utf-8")
        self.assertNotIn("<script>alert", page)
        self.assertNotIn("<img src=x", page)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt; &quot;q&quot;", page)
        self.assertNotIn(rlo, page)
        canvas = json.loads((self.out / "feed.json").read_text("utf-8"))["canvases"][0]
        self.assertEqual(len(canvas["description"]), 280)
        self.assertNotIn("<script>", (self.out / "feed.xml").read_text("utf-8"))

    def test_link_ignores_anything_the_artist_supplies(self):
        self.gh.add("a/x", 1, 1, url="https://evil.example/", link="https://evil.example/")
        self.gh.add("Zed/zed.github.io", 2, 2)
        self.run_build()
        text = (self.out / "index.html").read_text("utf-8") + (self.out / "feed.json").read_text("utf-8")
        self.assertNotIn("evil.example", text)
        self.assertIn('href="https://zed.github.io/"', text)

    def test_bad_cover_gets_the_placeholder(self):
        self.gh.add("a/garbage", 1, 1, cover=b"not an image")
        self.gh.add("a/huge", 2, 1, cover=b"x" * (build.COVER_MAX + 1))
        self.gh.add("a/missing", 3, 1, cover=None)
        self.gh.add("a/path", 4, 1, cover="../../etc/passwd")
        self.run_build()
        covers = {c["repo"]: c["cover"] for c in json.loads((self.out / "feed.json").read_text("utf-8"))["canvases"]}
        self.assertEqual(set(covers.values()), {"https://feed.heavymeta.art/placeholder.jpg"})
        self.assertEqual(len(covers), 4)
        self.assertFalse([p for p in self.gh.log if "a/huge/contents/cover.jpg" in p])

    def test_mature_flags(self):
        self.gh.add("a/own-flag", 1, 1, mature=True)
        self.gh.add("a/mod-flag", 2, 1, mature=False)
        self.gh.add("a/plain", 3, 1)
        (self.mod / "mature-repos.txt").write_text("a/mod-flag # nudity\n", "utf-8")
        self.run_build()
        flags = {c["repo"]: c["mature"] for c in json.loads((self.out / "feed.json").read_text("utf-8"))["canvases"]}
        self.assertEqual(flags, {"a/own-flag": True, "a/mod-flag": True, "a/plain": False})
        self.assertEqual((self.out / "index.html").read_text("utf-8").count('class="card mature"'), 2)

    def test_paused_lists_nothing_and_keeps_the_record(self):
        self.gh.add("a/x", 1, 1)
        self.run_build()
        before = self.index.read_text("utf-8")
        (self.mod / "config.yml").write_text("paused: true  # incident\n", "utf-8")
        self.gh.log.clear()
        self.run_build(now=T2)
        self.assertEqual(self.listed(), [])
        self.assertIn("Back soon", (self.out / "index.html").read_text("utf-8"))
        self.assertFalse(list((self.out / "covers").iterdir()))
        self.assertEqual(self.index.read_text("utf-8"), before)
        self.assertEqual(self.gh.log, [])

    def test_bad_config_fails_instead_of_unpausing(self):
        (self.mod / "config.yml").write_text("paused: yes please\n", "utf-8")
        with self.assertRaises(ValueError):
            self.run_build()

    def test_hold_lists_only_approved_accounts(self):
        self.gh.add("new/x", 1, 1)
        self.gh.add("known/y", 2, 2)
        (self.mod / "config.yml").write_text("hold_new_accounts: true\n", "utf-8")
        (self.mod / "approved-accounts.txt").write_text("2 # known\n", "utf-8")
        self.run_build()
        self.assertEqual(self.listed(), ["known/y"])

    def test_record_tracks_first_listing_and_changes(self):
        self.gh.add("a/old", 1, 1)
        self.run_build(now=T1)
        self.gh.add("a/new", 2, 1)
        self.gh.commits["a/old"] = SHA_B
        self.run_build(now=T2)
        records = {r["repo"]: r for r in json.loads(self.index.read_text("utf-8"))}
        self.assertEqual(records["a/old"]["first_listed"], "2026-12-21T19:00:00Z")
        self.assertEqual(records["a/old"]["last_changed"], "2026-12-22T19:00:00Z")
        self.assertEqual(records["a/old"]["last_commit"], SHA_B)
        self.assertEqual(self.listed(), ["a/new", "a/old"])  # newest first

    def test_unchanged_run_does_not_rewrite_the_record(self):
        self.gh.add("a/x", 1, 1)
        self.run_build(now=T1)
        before = self.index.read_text("utf-8")
        self.run_build(now=T2)
        self.assertEqual(self.index.read_text("utf-8"), before)

    def test_cache_skips_fetches_until_the_commit_changes(self):
        self.gh.add("a/x", 1, 1)
        self.run_build(cache=True)
        self.gh.log.clear()
        self.run_build(cache=True)
        self.assertFalse([p for p in self.gh.log if "/contents/" in p or "/git/trees/" in p])
        self.assertTrue((self.out / "covers" / f"1-{SHA_A[:10]}.jpg").exists())
        self.gh.commits["a/x"] = SHA_B
        self.run_build(cache=True)
        self.assertTrue([p for p in self.gh.log if "/contents/feed.json" in p])

    def test_incomplete_search_stops_the_build(self):
        self.gh.incomplete = True
        with self.assertRaises(build.ApiError):
            self.run_build()

    def test_show_more_after_48(self):
        for i in range(50):
            self.gh.add(f"a/c{i}", i + 1, 1)
        self.run_build()
        page = (self.out / "index.html").read_text("utf-8")
        self.assertEqual(page.count('class="card more"'), 2)
        self.assertIn('id="more"', page)


class ModerateCase(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def apply(self, action, target, reason="spam"):
        return moderate.apply(action, target, reason, "mod", directory=self.dir,
                              lookup=lambda name: (4242, "Renamed"), today="2026-12-21")

    def test_block_and_unblock_repo(self):
        self.assertIn("done", self.apply("block-repo", "Acc/Site"))
        self.assertIn("no change", self.apply("block-repo", "acc/site"))
        self.assertEqual((self.dir / "blocked-repos.txt").read_text("utf-8"),
                         "Acc/Site  # spam - 2026-12-21 - by mod\n")
        self.assertEqual(moderate.Moderation.load(self.dir).blocked_repos, {"acc/site"})
        self.assertIn("done", self.apply("unblock-repo", "ACC/site"))
        self.assertEqual(moderate.Moderation.load(self.dir).blocked_repos, set())

    def test_block_account_stores_the_numeric_id(self):
        self.apply("block-account", "someone")
        self.assertEqual(moderate.Moderation.load(self.dir).blocked_accounts, {4242})
        self.assertIn("Renamed", (self.dir / "blocked-accounts.txt").read_text("utf-8"))
        self.apply("unblock-account", "id:4242")
        self.assertEqual(moderate.Moderation.load(self.dir).blocked_accounts, set())

    def test_reason_cannot_add_lines(self):
        self.apply("block-repo", "a/b", reason="x\nevil/entry\n")
        self.assertEqual(moderate.Moderation.load(self.dir).blocked_repos, {"a/b"})

    def test_bad_targets_are_refused(self):
        for action, target in [("block-repo", "no-slash"), ("block-repo", "a/b/c"),
                               ("block-account", "a/b"), ("mark-mature", "a/b c")]:
            with self.assertRaises(SystemExit):
                self.apply(action, target)

    def test_mature_and_approve(self):
        self.apply("mark-mature", "a/b")
        self.apply("approve-account", "someone")
        mod = moderate.Moderation.load(self.dir)
        self.assertEqual((mod.mature_repos, mod.approved_accounts), ({"a/b"}, {4242}))

    def test_non_numeric_account_entry_fails_loudly(self):
        (self.dir / "blocked-accounts.txt").write_text("someone\n", "utf-8")
        with self.assertRaises(ValueError):
            moderate.Moderation.load(self.dir)


if __name__ == "__main__":
    unittest.main()
