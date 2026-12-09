# Publish a guide

To revise an article, open its [guide file](../web/content/guides) in GitHub,
edit it, and propose the change in a pull request. The next web build after
merge includes the edit.

For a new topic, copy this example to `web/content/guides/<topic>/<locale>.md`.
For example, use `web/content/guides/compare-remote-offers/en.md` for the English
edition. One file is enough to publish.

```markdown
---
slug: compare-remote-offers
title: "How to compare remote job offers"
description: "Check how the employer can hire and pay you before you accept."
published: 2026-12-05
---

Start with the written offer and check which country the employer can hire you in.

## What to confirm

- The currency and pay schedule.
- Whether you would be an employee or a contractor.

See also [how to find international remote jobs](/guides/remote-jobs-from-your-country).
```

Use `en.md`, `pt-BR.md`, or `es.md` for each edition. Give each translation
its own slug, title, description, and date in the same topic folder. The
Guides index, language links, and search metadata update automatically.

Link to related editions at `/guides/<slug>`. Keep published slugs and any
existing `{#section-id}` suffixes when editing so shared links keep working.

## Preview locally

From the repository root, install the web dependencies once, then build and
start the app.

```sh
npm --prefix web ci
npm --prefix web run build && npm --prefix web run start -- --port 3040
```

Open [the guides index](http://localhost:3040/guides) and check your article.
Stop the server and rerun the build-and-start command after an edit.

