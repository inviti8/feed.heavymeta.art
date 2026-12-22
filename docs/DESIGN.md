# Inkternity feed: design

Status: step 1 of the build order (this repository) is built, 2026-12-21; see section 13.
The app changes (section 3.1) and the domain are not done yet.

## 1. What this is

A public page at `feed.heavymeta.art` that lists canvases artists have exported
from Inkternity to their own GitHub account and chosen to list. Each entry is a
card with a cover image, a title and the artist's name. Clicking a card opens
the artist's own site.

The feed hosts nothing but the list and small copies of the cover images. Every
canvas stays in the artist's repository, served from the artist's GitHub Pages.

## 2. Decisions already made

- **Open at first.** Listing needs no portal account and no on-chain
  registration. There are no artists yet, so a gate would only slow adoption.
  Section 9 keeps room to add one later.
- **Hard moderation from day one.** The repository carries block lists, an
  immediate-removal workflow, a reporting path and a kill switch (section 6).
- **Opt in.** A canvas is listed only when the artist ticks a box at export.

## 3. How a canvas gets listed

### 3.1 What the app does (changes to Inkternity)

Export to GitHub gains a tick box, "List in the Inkternity feed", off by
default and remembered per canvas like the other export settings.

When it is ticked, a publish:

1. Writes `feed.json` at the root of the site (3.2).
2. Writes `cover.jpg` at the root of the site (3.3).
3. Adds the topic `inkternity-feed` to the repository, beside the existing
   `inkternity-site`.

When it is not ticked, a publish removes the topic and does not write the two
files, so unticking and republishing takes the canvas out of the feed.

### 3.2 `feed.json`

```json
{
  "generator": "inkternity",
  "version": 1,
  "repo": "account/site-name",
  "title": "The title from the export dialog",
  "description": "Optional, one or two sentences",
  "cover": "cover.jpg",
  "mature": false,
  "published": "2026-12-21T18:04:00Z"
}
```

- `repo` must equal the repository the file is found in. A site copied whole
  into another repository still carries the old value and is skipped.
- `mature` is the artist's own flag (section 6.5).
- Fields `key` and `sig` are reserved for the later gate (section 9). The
  builder ignores unknown fields.

### 3.3 Cover image

`cover.jpg`, 1200 x 675 (16:9), JPEG, under 400 kB.

Default: the view of the first waypoint, or the saved view when the canvas has
no waypoints. The export dialog offers "Choose a cover picture", the same way it
offers an icon today.

## 4. How the feed is built

One workflow, `build-feed.yml`, in this repository. It runs every hour, on any
push that touches `moderation/` or `site/`, and on manual dispatch.

Steps:

1. **Find.** Search GitHub for public, non-archived repositories with the topic
   `inkternity-feed`, newest push first.
2. **Filter.** Drop anything on a block list (section 6.1). This happens before
   any file of the repository is fetched.
3. **Validate.** For each remaining repository, read `feed.json` from the
   default branch through the GitHub API. Skip the repository when:
   - the file is missing, is not valid JSON, or is over 8 kB;
   - `generator` is not `inkternity` or `repo` does not match;
   - `scene.json` is missing (it is not an Inkternity export);
   - the repository has no Pages site.
4. **Cover.** Download the cover (refuse over 2 MB), decode it, and re-encode it
   as a 600 x 338 JPEG. A cover that does not decode gets the placeholder
   image. The feed serves only its own re-encoded copy, never the artist's
   file.
5. **Write.** Produce the site: `index.html`, `feed.json` (the full list, public,
   for anyone who wants to build on it), `feed.xml` (Atom), and `covers/`.
6. **Deploy** to GitHub Pages as a build artifact. Covers and the generated
   pages are not committed, so the repository does not grow.
7. **Record.** Commit `data/index.json` when the set of listed canvases changed
   (section 5).

The link on a card is always `https://<account>.github.io/<repo>/`, computed
from the repository name. No link supplied by the artist is ever used.

Every string from an artist (title, description, account name) is length
limited and HTML-escaped before it is written.

## 5. State kept in the repository

`data/index.json`, one record per listed canvas:

```json
{
  "repo": "account/site-name",
  "account_id": 1234567,
  "first_listed": "2026-12-21T19:00:00Z",
  "last_commit": "3f2a…",
  "last_changed": "2026-12-21T19:00:00Z"
}
```

It serves three purposes: the feed can sort by first listing, moderators can see
when content changed after it was listed, and git history is the audit trail of
what was listed when.

Accounts are tracked by numeric id as well as name, because a GitHub account can
be renamed.

## 6. Moderation

Anyone with write access to this repository is a moderator. Every moderation
action is a commit, so there is a record of who did what and when.

### 6.1 Block lists

Plain text, one entry per line, `#` for comments, an optional reason after the
entry.

| File | Blocks | Entry |
|---|---|---|
| `moderation/blocked-repos.txt` | one canvas | `account/site-name` |
| `moderation/blocked-accounts.txt` | everything an account publishes | numeric account id, with the name as a comment |

A blocked account stays blocked through a rename.

### 6.2 Immediate removal

`moderate.yml`, run by hand from the Actions tab or with `gh workflow run`:

| Input | Values |
|---|---|
| `action` | `block-repo`, `block-account`, `unblock-repo`, `unblock-account`, `mark-mature`, `unmark-mature` |
| `target` | `account/site-name` or an account name |
| `reason` | free text, written into the list and the commit message |

It edits the list, commits, and the push starts `build-feed.yml`. The entry is
gone from the feed in about two minutes. For `block-account` the workflow looks
up the numeric id itself.

### 6.3 Reporting

Each card has a "Report" link. It opens a new issue in this repository from an
issue form, with the canvas pre-filled and a required reason. Moderators act on
it with `moderate.yml` and close the issue.

Reports never remove anything by themselves. Automatic removal after N reports
would let anyone take down any artist.

### 6.4 Kill switch and hold

`moderation/config.yml`:

```yaml
paused: false            # true: the feed shows a "back soon" page and lists nothing
hold_new_accounts: false # true: an account's first canvas waits for approval
```

- `paused` is for an incident: one edit empties the feed while it is sorted out.
- `hold_new_accounts` is off for now, matching "open at first". When it is on,
  only accounts in `moderation/approved-accounts.txt` are listed, and
  `moderate.yml` gains `approve-account`. It can be switched on without any
  other change.

### 6.5 Mature content

A canvas flagged `mature` (by the artist in `feed.json`, or by a moderator in
`moderation/mature-repos.txt`) is listed with a blurred cover and a label. The
viewer clicks through to see it. A moderator's flag overrides the artist's.

### 6.6 What moderation here cannot do

- It removes a canvas from the feed only. The artist's site stays online in
  their account. Taking a site down goes through GitHub's own abuse reporting,
  and illegal content must be reported there.
- A listed artist can republish different content under the same repository.
  The builder records the commit it last saw and `data/index.json` shows the
  change, but a person still has to look.
- An account that is blocked can come back under a new GitHub account. Only the
  gate in section 9 raises the cost of that.

## 7. The page

Static HTML, CSS and a small script; no framework and no build step beyond the
Python script that writes it.

- A grid of cards, newest first: cover, title, artist name and avatar, date.
- 48 cards to start, with "Show more".
- A short header explaining what Inkternity is and how to list a canvas.
- A link to the content policy (`POLICY.md`) and to the report form.

## 8. Repository layout

```
.github/workflows/build-feed.yml
.github/workflows/moderate.yml
.github/ISSUE_TEMPLATE/report.yml
builder/build.py            find, filter, validate, covers, write
builder/moderate.py         list edits used by moderate.yml
builder/tests/              unit tests with recorded API responses
site/                       template, CSS, script, placeholder cover
moderation/                 block lists, mature list, config.yml
data/index.json             state (section 5)
docs/DESIGN.md              this file
POLICY.md                   what may be listed
CNAME                       feed.heavymeta.art
```

Permissions: `build-feed.yml` needs `contents: write` (for `data/index.json`),
`pages: write` and `id-token: write`. `moderate.yml` needs `contents: write`.
The built-in token is enough for the search and for reading public
repositories; no personal token and no secret is needed.

## 9. Adding a gate later

The intended gate is the existing verifiable publishing registration, which can
only exist when the Heavymeta portal authorised it:

1. The app signs `feed.json` with its key and fills `key` and `sig`.
2. The builder checks the signature and that the key is in the on-chain
   registry.
3. `config.yml` gets `require_registration: true`, and a
   `moderation/blocked-keys.txt` list becomes possible. A key block follows the
   artist across GitHub accounts.

Nothing in sections 3 to 8 has to change for this; it adds one check in the
validate step.

## 10. Limits and risks

- **Search limit.** GitHub search returns at most 1,000 results per query. Far
  off; when it matters, split the query by push date.
- **Scheduled workflows stop** when a public repository has had no activity for
  60 days. `data/index.json` commits count as activity, but a quiet two months
  would pause the feed. GitHub sends a warning email first; re-enabling is one
  click.
- **Schedule delay.** Hourly runs can start late at busy times. A new canvas
  may take up to about an hour and a half to appear.
- **Open listing means anyone can list.** That is the accepted cost of having no
  gate. The answer is section 6, and switching on the hold or the gate when
  abuse starts.

## 11. Build order

1. **Feed repository:** builder, the two workflows, block lists, kill switch,
   report form, the page. Tested against one or two hand-made test
   repositories carrying the topic and a `feed.json`.
2. **App:** the tick box, `feed.json`, the topic add and remove, and a cover
   taken from the existing icon as a stopgap.
3. **App:** the real cover render and "Choose a cover picture".
4. **Domain:** `CNAME` and the DNS record for `feed.heavymeta.art`.
5. Later, when needed: hold, mature list tooling, the gate.

## 12. Decisions on the former open questions

Settled by the owner on 2026-12-21.

1. **Content policy.** The same as the Heavymeta Collective's own: Bylaws
   section 10.5 "Content Standards" and the Acceptable Use section of the Terms
   of Service. In the owner's words: "allow the same art content allowed in an
   art museum, no porn. Classical nudity is ok, as long as the focus is not on
   genitalia specifically." `POLICY.md` restates it and says what applies to
   listers who are not members.
2. **Mature content.** Pornography is never listed; it is blocked, not marked
   mature. Artistic nudity is allowed and, as section 10.5(f) of the Bylaws
   requires for public pages, is shown behind a blur the visitor chooses to
   remove (6.5).
3. **Moderators.** The owner only, to start.
4. **Cover default.** The first waypoint, with a way for the artist to choose
   another (an Inkternity matter; the contract in 3.3 is unchanged).
5. **Description.** Yes: the export dialog gets a description field.
6. **DNS.** The owner adds the record for `feed.heavymeta.art`.

## 13. As built (step 1 of the build order)

Built 2026-12-21: the builder, both workflows, the lists, the kill switch, the
hold, the report form, the page, `POLICY.md`. Where the build differs from the
sections above:

- **`moderate.yml` needs `actions: write`** as well as `contents: write`. A push
  made by a workflow's own token does not start other workflows, so the
  moderation workflow starts `build-feed.yml` itself instead of relying on the
  push (6.2).
- **`build-feed.yml` also runs on pushes to `builder/`**, and runs the unit
  tests before it builds, so a broken builder does not deploy.
- **Validation reads the repository's root tree** at one pinned commit (the git
  trees API) for file sizes and for `scene.json`, then fetches `feed.json` and
  the cover at that same commit. `version` must be `1`.
- **The cover name** must be a plain file name at the site root. JPEG, PNG and
  WebP decode; anything else gets the placeholder.
- **A cover cache** (`actions/cache`, keyed by repository id and commit) keeps
  re-encoded covers between runs, since they are not committed. An unchanged
  canvas costs one API call per run.
- **The hold is already built** (6.4): `approved-accounts.txt` and the
  `approve-account` / `unapprove-account` actions exist; it is switched off.
- **`data/index.json` is committed whenever a record changes**, which includes a
  listed canvas getting a new commit, not only when the set changes. That is
  what makes "content changed after listing" visible in git history.
- **A paused build leaves `data/index.json` alone**, so first-listed dates
  survive a pause.
- **If GitHub cannot be read** (rate limit, incomplete search), the build fails
  and the deployed site stays as it was, instead of deploying a partial list.
- **Cards are dated and ordered by first listing**, the feed's own clock.
  `published` from the artist is passed through in the public `feed.json` only.
- **The custom domain** is set in the repository's Pages settings; with
  deployment from a workflow the `CNAME` file alone does not set it.

Not yet done: a test against hand-made repositories carrying the topic (needs
the repository pushed and Pages switched on), steps 2 to 4 of the build order.
