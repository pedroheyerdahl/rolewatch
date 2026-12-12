# Rolewatch

**Find work beyond the usual job boards.**

Rolewatch matches openings from employer job boards, careers sites, and public employment feeds to the work you want. Upload your CV to draft a profile, then tell Rolewatch what you’re looking for. Your inbox shows why each opening fits and what you still need to confirm before applying.

**[Open Rolewatch](https://rolewatch.app/)**

Hosted signup is open by default. The operator can require invitations in [pilot access settings](docs/OPERATIONS.md#pilot-access-and-usage).

![The Rolewatch inbox showing two example roles and the evidence behind a recommended match](docs/rolewatch-inbox.webp)

The inbox puts the shortlist beside the job details, so you can see why a role matched, open the original posting, and decide whether to apply. [Design notes](DESIGN.md)

## How it works

1. **Set your preferences.** Review your profile and choose the work you want, where you can work, and what you want to earn. Saving your first preferences or changing them queues matching right away.
2. **Review your matches.** Rolewatch checks the boards you watch and looks for relevant work in a shared index of openings. After each of the shared index’s two daily board refreshes, it checks again for active accounts. Each match shows evidence from the posting and flags details such as whether a remote job hires in your country.
3. **Keep track of applications.** Apply on the employer’s site and record your progress, or skip a role and optionally save a reason. Rolewatch keeps those decisions when it checks the opening again.

## Architecture at a glance

![Source discovery finds boards and careers sites for the shared index. The worker checks watched boards and matches indexed openings to each workspace. Both paths feed evidence-based screening.](docs/rolewatch-flow.svg)

Source discovery uses Exa to find places that publish jobs, including careers sites for the companies users ask to cover. The worker reads those sources into the shared index, so a board discovered for one employer can supply openings to any workspace.

LangGraph screening combines deterministic checks on structured posting facts with LLM interpretation. It validates quotes against the employer posting and checks cited facts against your profile. When a core requirement needs more information, the result can include a profile question. Your answer updates the profile and queues affected openings for another assessment. [Architecture details](docs/ARCHITECTURE.md) · [Mermaid source](docs/rolewatch-flow.mmd) · [Regenerate the diagram](docs/DEVELOPMENT.md#regenerate-the-readme-diagram)

## Develop and verify

[Local setup and tests](docs/DEVELOPMENT.md) · [Deployment and operations](docs/OPERATIONS.md)

[Publish a guide](docs/GUIDES.md)
