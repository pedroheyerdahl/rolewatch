# Rolewatch

**Find work beyond the usual job boards.**

Rolewatch is an AI job search app. Upload your CV to autofill your profile, then get search suggestions based on your experience and preferences. Rolewatch uses your search brief to find the work you want, even under titles you wouldn’t think to search for. Its search agent follows leads across hiring platforms and company careers pages and adapts later searches using your applications and skip reasons. Your inbox is tailored to you, so you can focus on applying to the jobs that fit you best.

**[Open Rolewatch](https://rolewatch.app/)**

Hosted signup is open by default. The operator can require invitations in [pilot access settings](docs/OPERATIONS.md#pilot-access-and-usage).

![The Rolewatch inbox showing two example roles and the evidence behind a recommended match](docs/rolewatch-inbox.webp)

The inbox puts the shortlist beside the job details, so you can see why a role matched, open the original posting, and decide whether to apply. [Design notes](DESIGN.md)

## How it works

1. **Set your search.** Review the profile Rolewatch filled in from your CV, then confirm the work you want, where you can work, and what you want to earn.
2. **Review verified openings.** Rolewatch follows leads to employer postings and checks that each opening is still active. The inbox shows the evidence behind each match and flags details the posting leaves unclear, such as whether a remote job hires in your country.
3. **Track your decisions.** Apply on the employer’s site, then record your application and follow its progress in Rolewatch. You can also skip a role and give a reason that helps guide future searches.

## Architecture at a glance

![Rolewatch service architecture. Next.js uses WorkOS for sign-in and sends requests to FastAPI. The API and Python worker use PostgreSQL for runs, assessments, and decisions. The worker's adaptive search agent uses earlier Exa leads and application or skip feedback to revise queries. The worker verifies employer postings before LangGraph screening, which checks evidence and looks up missing eligibility details. FastAPI and the worker use the OpenAI API.](docs/rolewatch-flow.svg)

The search agent uses job titles, excerpts, and lead status from earlier searches to choose its next Exa queries and decide which leads to inspect. It records which saved decisions shape a feedback-driven query. For example, skipping a role because it excludes Brazil can lead to a query for similar roles that explicitly hire there.

LangGraph screening combines deterministic checks on structured posting facts with LLM interpretation. It validates quotes against the employer posting and checks cited facts against your profile. When a core requirement needs more information, the result can include a profile question. Your answer updates the profile and queues affected openings for another assessment. [Architecture details](docs/ARCHITECTURE.md) · [Mermaid source](docs/rolewatch-flow.mmd) · [Regenerate the diagram](docs/DEVELOPMENT.md#regenerate-the-readme-diagram)

## Develop and verify

Run `npm --prefix web run preview:onboarding` and open `http://127.0.0.1:32620` to try the public flow with live employer listings and a local signup fixture. Install the server dependencies with uv first. Résumé autofill uses the regular importer and `OPENAI_API_KEY` from your environment or the repository’s `.env`.

[Local setup and tests](docs/DEVELOPMENT.md) · [Deployment and operations](docs/OPERATIONS.md)

[Publish a guide](docs/GUIDES.md)
