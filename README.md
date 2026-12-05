# Rolewatch

**Find work beyond the usual job boards.**

Rolewatch is an AI job search app. Upload your CV to autofill your profile, then get search suggestions based on your experience and preferences. Rolewatch uses your search brief to find the work you want, even under titles you wouldn’t think to search for. Its search agent follows leads across hiring platforms and company careers pages and adapts later searches using your applications and skip reasons. Your inbox is tailored to you, so you can focus on applying to the jobs that fit you best.

**[Open Rolewatch](https://rolewatch.app/)**

Workspace access is invite-only during the pilot.

![The Rolewatch inbox showing two example roles and the evidence behind a recommended match](docs/rolewatch-inbox.webp)

The inbox puts the shortlist beside the job details, so you can see why a role matched, open the original posting, and decide whether to apply. [Design notes](DESIGN.md)

## How it works

1. **Set your search.** Review the profile Rolewatch filled in from your CV, then confirm the work you want, where you can work, and what you want to earn.
2. **Review verified openings.** Rolewatch follows leads to employer postings and checks that each opening is still active. The inbox shows the evidence behind each match and flags details the posting leaves unclear, such as whether a remote job hires in your country.
3. **Track your decisions.** Apply on the employer’s site, then record your application and follow its progress in Rolewatch. You can also skip a role and give a reason that helps guide future searches.

## Architecture at a glance

```mermaid
flowchart LR
    Profile["Profile and preferences"] --> Search["AI discovery"]
    Search --> Verify["Employer verification"]
    Verify --> Screen["AI screening"]
    Screen --> Inbox["Job inbox"]
    Inbox -. Applications and skip reasons .-> Search
```

Next.js and FastAPI serve the app. A Python worker runs discovery and LangGraph screening, with progress saved in PostgreSQL. [Architecture details](docs/ARCHITECTURE.md)

## Develop and verify

[Local setup and tests](docs/DEVELOPMENT.md) · [Deployment and operations](docs/OPERATIONS.md)

[Publish a guide](docs/GUIDES.md)
