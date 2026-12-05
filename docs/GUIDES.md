# Publish a guide

Each Markdown file in `web/content/guides/<topic>/<locale>.md` publishes one
language edition. Create a folder for a new topic. Use a language tag such as
`en`, `pt-BR`, or `es` for the filename. One edition is enough to publish.

Copy this into `web/content/guides/compare-remote-offers/en.md` and replace the
example text and date with your own.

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

The title becomes the page heading. Start body sections at `##`. Use standard
Markdown links, lists, and pipe tables. For a related guide, link to
`/guides/<slug>` using the `slug` of the edition you want readers to open.
Give each table a section heading. If the first column labels each row, wrap
those labels in `**bold**` so screen readers can announce them as row headers.
To keep a section link working when you rename its heading, end the heading
with its existing ID, as in `## What to confirm {#before-applying}`.

To add a translation, put another locale file in the same topic folder. Give it
its own translated title and description, publication date, and unique slug.
Keep a published slug when editing an edition so existing links keep working.
The index, language links, and search metadata update from the files.

From the repository root, install dependencies and start the preview.

```sh
npm --prefix web ci
npm --prefix web run dev -- --port 3039
```

Open [the guides index](http://localhost:3039/guides), follow your edition, and
check its links. Open a normal pull request with your Markdown changes when
the guide is ready to publish.
