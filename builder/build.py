#!/usr/bin/env python3
"""Build the Inkternity feed: find, filter, validate, covers, write.

See docs/DESIGN.md section 4. Run from anywhere:

    python builder/build.py --out _site
"""
from __future__ import annotations

import argparse
import html
import io
import json
import os
import shutil
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import warnings
from datetime import datetime, timezone
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

sys.path.insert(0, str(Path(__file__).resolve().parent))
from moderate import Moderation  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
API = "https://api.github.com"
TOPIC = "inkternity-feed"

FEED_JSON_MAX = 8 * 1024
COVER_MAX = 2 * 1024 * 1024
COVER_SIZE = (600, 338)
COVER_MAX_PIXELS = 40_000_000
COVER_NAME_CHARS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-")
TITLE_MAX = 80
DESCRIPTION_MAX = 280
PAGE_SIZE = 48
SEARCH_PAGES = 10  # GitHub search stops at 1,000 results (DESIGN.md section 10)

# Direction marks and overrides: they can make a title read as something else.
BIDI_CONTROLS = {chr(c) for c in (0x061C, 0x200E, 0x200F, *range(0x202A, 0x202F), *range(0x2066, 0x206A))}


class Skip(Exception):
    """This repository is not listed; the build goes on."""


class ApiError(Exception):
    """GitHub could not be read. The build stops and the deployed site stays as it is."""


# ---------------------------------------------------------------- GitHub

class GitHub:
    def __init__(self, token: str | None = None):
        self.token = token
        self.calls = 0

    def get(self, path: str, accept: str = "application/vnd.github+json",
            max_bytes: int = 5_000_000) -> bytes:
        headers = {
            "Accept": accept,
            "User-Agent": "inkternity-feed-builder",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        error: Exception | None = None
        for attempt in range(3):
            self.calls += 1
            try:
                request = urllib.request.Request(f"{API}/{path}", headers=headers)
                with urllib.request.urlopen(request, timeout=30) as response:
                    data = response.read(max_bytes + 1)
                if len(data) > max_bytes:
                    raise Skip(f"{path} is over {max_bytes} bytes")
                return data
            except urllib.error.HTTPError as e:
                limited = e.code == 429 or (e.code == 403 and (
                    e.headers.get("x-ratelimit-remaining") == "0" or e.headers.get("retry-after")))
                if limited:
                    raise ApiError(f"rate limited at {path}") from e
                if e.code in (403, 404, 409, 410, 422, 451):
                    raise Skip(f"{path}: HTTP {e.code}") from e
                error = e
            except OSError as e:  # network trouble, timeouts
                error = e
            time.sleep(2 * (attempt + 1))
        raise ApiError(f"{path}: {error}")

    def json(self, path: str, max_bytes: int = 5_000_000):
        return json.loads(self.get(path, max_bytes=max_bytes))

    def raw(self, path: str, max_bytes: int) -> bytes:
        return self.get(path, accept="application/vnd.github.raw+json", max_bytes=max_bytes)

    def text(self, path: str, accept: str) -> str:
        return self.get(path, accept=accept, max_bytes=1000).decode("ascii", "replace").strip()


# ---------------------------------------------------------------- steps

def find(gh) -> list[dict]:
    """Step 1: public, non-archived repositories carrying the topic, newest push first."""
    query = urllib.parse.quote(f"topic:{TOPIC} is:public archived:false")
    repos, seen = [], set()
    for page in range(1, SEARCH_PAGES + 1):
        try:
            data = gh.json(f"search/repositories?q={query}&sort=updated&order=desc&per_page=100&page={page}")
        except Skip as e:
            raise ApiError(f"search failed: {e}") from e
        if data.get("incomplete_results"):
            # A partial answer would silently drop listed canvases. Try again next run.
            raise ApiError("search returned incomplete results")
        items = data.get("items") or []
        for item in items:
            if item["id"] not in seen:
                seen.add(item["id"])
                repos.append(item)
        if len(items) < 100:
            break
    return repos


def filter_reason(repo: dict, mod: Moderation) -> str | None:
    """Step 2: why a repository is dropped before any of its files is fetched."""
    owner_id = int(repo["owner"]["id"])
    if repo.get("private") or repo.get("archived") or repo.get("disabled"):
        return "private, archived or disabled"
    if owner_id in mod.blocked_accounts:
        return "account is blocked"
    if repo["full_name"].lower() in mod.blocked_repos:
        return "repository is blocked"
    if mod.hold_new_accounts and owner_id not in mod.approved_accounts:
        return "held: account is not approved yet"
    return None


def clean_text(value, limit: int) -> str:
    """One line of plain text from an artist, with invisible trickery removed."""
    if not isinstance(value, str):
        return ""
    out = []
    for ch in unicodedata.normalize("NFC", value):
        category = unicodedata.category(ch)
        if category == "Cc":
            out.append(" ")
        elif category in ("Cs", "Co", "Cn") or ch in BIDI_CONTROLS:
            continue
        else:
            out.append(ch)
    text = " ".join("".join(out).split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def clean_time(value) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return iso(parsed)


def reencode_cover(data: bytes) -> bytes | None:
    """Step 4: decode an artist's cover and re-encode it small. None if it does not decode."""
    from PIL import Image, ImageOps

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error")  # decompression-bomb warnings become refusals
            image = Image.open(io.BytesIO(data), formats=["JPEG", "PNG", "WEBP"])
            if image.width * image.height > COVER_MAX_PIXELS:
                return None
            image = ImageOps.exif_transpose(image).convert("RGB")
            image = ImageOps.fit(image, COVER_SIZE, Image.Resampling.LANCZOS)
            out = io.BytesIO()
            image.save(out, "JPEG", quality=82, optimize=True, progressive=True)
            return out.getvalue()
    except Exception:
        return None


def validate(gh, repo: dict) -> tuple[dict, bytes | None]:
    """Steps 3 and 4 for one repository, pinned to one commit.

    Returns the entry and the re-encoded cover (None: use the placeholder).
    Raises Skip when the repository is not a valid listing.
    """
    full = repo["full_name"]
    quoted = urllib.parse.quote(full)
    commit = repo["_commit"]

    tree = gh.json(f"repos/{quoted}/git/trees/{commit}")
    files = {e["path"]: e for e in tree.get("tree", []) if e.get("type") == "blob"}
    if "feed.json" not in files:
        raise Skip("no feed.json")
    if files["feed.json"].get("size", 0) > FEED_JSON_MAX:
        raise Skip("feed.json is over 8 kB")
    if "scene.json" not in files:
        raise Skip("no scene.json: not an Inkternity export")

    try:
        feed = json.loads(gh.raw(f"repos/{quoted}/contents/feed.json?ref={commit}", FEED_JSON_MAX).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise Skip("feed.json is not valid JSON")
    if not isinstance(feed, dict):
        raise Skip("feed.json is not an object")
    if feed.get("generator") != "inkternity":
        raise Skip("generator is not inkternity")
    if feed.get("version") != 1:
        raise Skip("unsupported feed.json version")
    if not isinstance(feed.get("repo"), str) or feed["repo"].lower() != full.lower():
        raise Skip("repo in feed.json does not match the repository")
    title = clean_text(feed.get("title"), TITLE_MAX)
    if not title:
        raise Skip("no title")

    cover = None
    name = feed.get("cover")
    if (isinstance(name, str) and 0 < len(name) <= 64 and set(name) <= COVER_NAME_CHARS
            and not name.startswith(".") and name in files
            and 0 < files[name].get("size", 0) <= COVER_MAX):
        try:
            cover = reencode_cover(gh.raw(f"repos/{quoted}/contents/{name}?ref={commit}", COVER_MAX))
        except Skip:
            cover = None

    entry = {
        "repo": full,
        "repo_id": int(repo["id"]),
        "account": repo["owner"]["login"],
        "account_id": int(repo["owner"]["id"]),
        "title": title,
        "description": clean_text(feed.get("description"), DESCRIPTION_MAX),
        "mature": feed.get("mature") is True,
        "published": clean_time(feed.get("published")),
        "commit": commit,
    }
    return entry, cover


def head_commit(gh, repo: dict) -> str:
    branch = urllib.parse.quote(repo["default_branch"], safe="")
    sha = gh.text(f"repos/{urllib.parse.quote(repo['full_name'])}/commits/{branch}",
                  accept="application/vnd.github.sha")
    if len(sha) != 40 or any(c not in "0123456789abcdef" for c in sha):
        raise Skip("default branch has no commit")
    return sha


class Cache:
    """Validated entries and covers by repository id, reused while the commit is unchanged."""

    def __init__(self, directory: Path | None):
        self.dir = directory
        self.used: set[str] = set()
        if directory:
            directory.mkdir(parents=True, exist_ok=True)

    def load(self, repo: dict) -> tuple[dict, bytes | None] | None:
        if not self.dir:
            return None
        meta = self.dir / f"{repo['id']}.json"
        try:
            saved = json.loads(meta.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        entry = saved.get("entry") or {}
        if (entry.get("commit") != repo["_commit"] or entry.get("repo") != repo["full_name"]
                or entry.get("account_id") != repo["owner"]["id"]):
            return None
        cover_file = self.dir / f"{repo['id']}.jpg"
        cover = cover_file.read_bytes() if saved.get("has_cover") and cover_file.exists() else None
        if saved.get("has_cover") and cover is None:
            return None
        self.used.add(str(repo["id"]))
        return entry, cover

    def save(self, repo: dict, entry: dict, cover: bytes | None) -> None:
        if not self.dir:
            return
        (self.dir / f"{repo['id']}.json").write_text(
            json.dumps({"entry": entry, "has_cover": cover is not None}), encoding="utf-8")
        if cover is not None:
            (self.dir / f"{repo['id']}.jpg").write_bytes(cover)
        self.used.add(str(repo["id"]))

    def prune(self) -> None:
        if not self.dir:
            return
        for path in self.dir.iterdir():
            if path.stem not in self.used:
                path.unlink()


# ---------------------------------------------------------------- output

def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def site_url(account: str, repo_name: str) -> str:
    """The card link, always computed from the repository name (never artist-supplied)."""
    host = f"{account.lower()}.github.io"
    if repo_name.lower() == host:
        return f"https://{host}/"
    return f"https://{host}/{urllib.parse.quote(repo_name)}/"


def esc(value) -> str:
    return html.escape(str(value), quote=True)


def render_card(c: dict, position: int, feed_repo: str) -> str:
    report = f"https://github.com/{feed_repo}/issues/new?" + urllib.parse.urlencode({
        "template": "report.yml", "title": f"Report: {c['repo']}", "canvas": c["repo"]})
    listed = datetime.fromisoformat(c["first_listed"].replace("Z", "+00:00"))
    classes = "card" + (" mature" if c["mature"] else "") + (" more" if position >= PAGE_SIZE else "")
    reveal = ('<button class="reveal" type="button">Mature content<span>Show cover</span></button>'
              if c["mature"] else "")
    description = f'<p class="desc">{esc(c["description"])}</p>' if c["description"] else ""
    return f"""<article class="{classes}">
  <div class="cover"><a href="{esc(c['url'])}" rel="noopener ugc" tabindex="-1" aria-hidden="true"><img src="{esc(c['cover'])}" width="{COVER_SIZE[0]}" height="{COVER_SIZE[1]}" loading="lazy" alt=""></a>{reveal}</div>
  <div class="meta">
    <h2><a href="{esc(c['url'])}" rel="noopener ugc">{esc(c['title'])}</a></h2>
    {description}
    <p class="by"><img src="https://avatars.githubusercontent.com/u/{int(c['account_id'])}?s=48" width="24" height="24" loading="lazy" alt=""><span>{esc(c['account'])}</span><time datetime="{esc(c['first_listed'])}">{listed.day} {listed.strftime('%b %Y')}</time>{'<span class="tag">Mature</span>' if c['mature'] else ''}</p>
    <a class="report" href="{esc(report)}" rel="noopener">Report</a>
  </div>
</article>"""


def render_atom(canvases: list[dict], base_url: str, now: str) -> str:
    host = urllib.parse.urlparse(base_url).netloc
    updated = max([c["last_changed"] for c in canvases], default=now)
    parts = [
        '<?xml version="1.0" encoding="utf-8"?>',
        '<feed xmlns="http://www.w3.org/2005/Atom">',
        "  <title>Inkternity feed</title>",
        f'  <link href="{esc(base_url)}/"/>',
        f'  <link rel="self" href="{esc(base_url)}/feed.xml"/>',
        f"  <id>{xml_escape(base_url)}/</id>",
        f"  <updated>{updated}</updated>",
    ]
    for c in canvases:
        parts += [
            "  <entry>",
            f"    <id>tag:{xml_escape(host)},2026:canvas/{c['repo_id']}</id>",
            f"    <title>{xml_escape(c['title'])}</title>",
            f'    <link href="{esc(c["url"])}"/>',
            f"    <author><name>{xml_escape(c['account'])}</name></author>",
            f"    <published>{c['first_listed']}</published>",
            f"    <updated>{c['last_changed']}</updated>",
        ]
        if c["description"]:
            parts.append(f"    <summary>{xml_escape(c['description'])}</summary>")
        parts.append("  </entry>")
    parts.append("</feed>")
    return "\n".join(parts) + "\n"


def write_site(out: Path, site_dir: Path, canvases: list[dict], covers: dict[int, bytes],
               paused: bool, now: str, base_url: str, feed_repo: str) -> None:
    """Step 5: index.html, feed.json, feed.xml, covers/ and the static files."""
    if out.exists():
        shutil.rmtree(out)
    (out / "covers").mkdir(parents=True)
    for name in ("style.css", "feed.js", "placeholder.jpg"):
        shutil.copy(site_dir / name, out / name)
    cname = ROOT / "CNAME"
    if cname.exists():
        shutil.copy(cname, out / "CNAME")

    public = []
    for c in canvases:
        c["url"] = site_url(c["account"], c["repo"].split("/", 1)[1])
        if c["repo_id"] in covers:
            c["cover"] = f"covers/{c['repo_id']}-{c['commit'][:10]}.jpg"
            (out / c["cover"]).write_bytes(covers[c["repo_id"]])
        else:
            c["cover"] = "placeholder.jpg"
        public.append({
            "repo": c["repo"], "account": c["account"], "account_id": c["account_id"],
            "title": c["title"], "description": c["description"], "url": c["url"],
            "cover": f"{base_url}/{c['cover']}", "mature": c["mature"],
            "published": c["published"], "first_listed": c["first_listed"],
            "last_changed": c["last_changed"], "last_commit": c["commit"],
        })

    (out / "feed.json").write_text(json.dumps(
        {"generator": "inkternity-feed", "version": 1, "generated": now, "paused": paused,
         "count": len(public), "canvases": public}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (out / "feed.xml").write_text(render_atom(canvases, base_url, now), encoding="utf-8")

    if paused:
        cards = '<p class="empty">The feed is paused for maintenance. Back soon.</p>'
    elif not canvases:
        cards = '<p class="empty">No canvases are listed yet. Yours could be the first.</p>'
    else:
        cards = "\n".join(render_card(c, i, feed_repo) for i, c in enumerate(canvases))
    more = ('<button id="more" class="more-button" type="button" hidden>Show more</button>'
            if len(canvases) > PAGE_SIZE else "")
    page = (site_dir / "index.html").read_text(encoding="utf-8")
    for key, value in {
        "cards": cards, "more": more,
        "policy_url": esc(f"https://github.com/{feed_repo}/blob/main/POLICY.md"),
        "report_url": esc(f"https://github.com/{feed_repo}/issues/new?template=report.yml"),
        "generated": esc(now), "page_size": str(PAGE_SIZE),
    }.items():
        page = page.replace("{{" + key + "}}", value)
    (out / "index.html").write_text(page, encoding="utf-8")


def load_index(path: Path) -> dict[str, dict]:
    if not path.exists():
        return {}
    return {r["repo"].lower(): r for r in json.loads(path.read_text(encoding="utf-8"))}


def build(gh, out: Path, moderation_dir: Path, site_dir: Path, index_path: Path,
          cache_dir: Path | None = None, now: datetime | None = None,
          base_url: str = "https://feed.heavymeta.art",
          feed_repo: str = "inviti8/feed.heavymeta.art", log=print) -> list[dict]:
    now_iso = iso(now or datetime.now(timezone.utc))
    mod = Moderation.load(moderation_dir)

    if mod.paused:
        # Kill switch: list nothing, fetch nothing, and leave data/index.json alone so
        # first-listed dates survive the pause.
        log("paused: writing the back-soon page")
        write_site(out, site_dir, [], {}, True, now_iso, base_url, feed_repo)
        return []

    old = load_index(index_path)
    cache = Cache(cache_dir)
    canvases, covers = [], {}
    for repo in find(gh):
        full = repo["full_name"]
        reason = filter_reason(repo, mod)
        if reason:
            log(f"drop {full}: {reason}")
            continue
        try:
            if not repo.get("has_pages"):
                raise Skip("no Pages site")
            repo["_commit"] = head_commit(gh, repo)
            hit = cache.load(repo)
            entry, cover = hit if hit else validate(gh, repo)
            if not hit:
                cache.save(repo, entry, cover)
        except Skip as e:
            log(f"skip {full}: {e}")
            continue
        entry = dict(entry)
        previous = old.get(full.lower())
        if previous and previous.get("account_id") != entry["account_id"]:
            previous = None  # the name was taken over by a different account
        entry["first_listed"] = previous["first_listed"] if previous else now_iso
        entry["last_changed"] = (previous["last_changed"]
                                 if previous and previous.get("last_commit") == entry["commit"] else now_iso)
        # A moderator's flag overrides the artist's (section 6.5).
        entry["mature"] = entry["mature"] or full.lower() in mod.mature_repos
        if cover is not None:
            covers[entry["repo_id"]] = cover
        canvases.append(entry)
        log(f"list {full}")
    cache.prune()

    canvases.sort(key=lambda c: c["repo"].lower())
    canvases.sort(key=lambda c: c["first_listed"], reverse=True)
    write_site(out, site_dir, canvases, covers, False, now_iso, base_url, feed_repo)

    # Step 7: the record. Only rewritten when something in it changed.
    records = sorted(({"repo": c["repo"], "account_id": c["account_id"],
                       "first_listed": c["first_listed"], "last_commit": c["commit"],
                       "last_changed": c["last_changed"]} for c in canvases),
                     key=lambda r: r["repo"].lower())
    text = json.dumps(records, indent=2) + "\n"
    if not index_path.exists() or index_path.read_text(encoding="utf-8") != text:
        index_path.parent.mkdir(parents=True, exist_ok=True)
        index_path.write_text(text, encoding="utf-8", newline="\n")
        log("data/index.json changed")
    log(f"{len(canvases)} canvases listed")
    return canvases


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "_site")
    parser.add_argument("--cache", type=Path, default=ROOT / ".cache" / "covers")
    args = parser.parse_args(argv)
    gh = GitHub(os.environ.get("GITHUB_TOKEN") or None)
    try:
        build(gh, args.out, ROOT / "moderation", ROOT / "site", ROOT / "data" / "index.json",
              cache_dir=args.cache,
              base_url=os.environ.get("FEED_BASE_URL", "https://feed.heavymeta.art").rstrip("/"),
              feed_repo=os.environ.get("GITHUB_REPOSITORY") or "inviti8/feed.heavymeta.art")
    except ApiError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(f"{gh.calls} API calls")
    return 0


if __name__ == "__main__":
    sys.exit(main())
