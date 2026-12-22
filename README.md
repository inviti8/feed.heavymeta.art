# feed.heavymeta.art

The Inkternity feed: a public page listing canvases that artists exported from
Inkternity to their own GitHub account and chose to list. The feed hosts only
the list and small copies of the covers. Design: [docs/DESIGN.md](docs/DESIGN.md).
What may be listed: [POLICY.md](POLICY.md).

## How it runs

`.github/workflows/build-feed.yml` runs every hour, on pushes that touch
`moderation/`, `site/` or `builder/`, and by hand. It searches GitHub for the
topic `inkternity-feed`, drops blocked entries, validates each `feed.json`,
re-encodes covers, deploys the site to GitHub Pages and commits
`data/index.json` when the listing changed.

## Moderating

Run the **Moderate** workflow from the Actions tab, or:

```
gh workflow run moderate.yml -f action=block-repo    -f target=account/site-name -f reason="..."
gh workflow run moderate.yml -f action=block-account -f target=account          -f reason="..."
gh workflow run moderate.yml -f action=mark-mature   -f target=account/site-name -f reason="..."
```

Actions: `block-repo`, `unblock-repo`, `block-account`, `unblock-account`,
`mark-mature`, `unmark-mature`, `approve-account`, `unapprove-account`. For an
account that was deleted or renamed, give `id:<number>` instead of the name.
The workflow commits the list edit and starts a rebuild; the entry is gone in
about two minutes.

**Kill switch:** set `paused: true` in `moderation/config.yml` and push. The
feed shows a "back soon" page and lists nothing until it is set back.

**Hold:** set `hold_new_accounts: true` to list only accounts in
`moderation/approved-accounts.txt`.

## Working on it

```
pip install -r builder/requirements.txt
python -m unittest discover -s builder/tests
GITHUB_TOKEN=$(gh auth token) python builder/build.py --out _site
```

The last command reads GitHub and writes `_site/` (ignored by git). It also
rewrites `data/index.json` if the listing changed; do not commit that from a
local run.

## One-time setup of the repository

1. Settings > Pages > Source: **GitHub Actions**.
2. Settings > Pages > Custom domain: `feed.heavymeta.art`, after the DNS record
   (a `CNAME` from `feed` to `inviti8.github.io`) exists.
