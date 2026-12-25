# Rolewatch AI workflows

This document holds the standing decisions for every model and paid-provider step in Rolewatch: what each step must deliver, where it sits in the pipeline, which tool runs it, and how a change is measured before it merges. [Architecture](ARCHITECTURE.md) describes how the services run. Runs find openings in one shared job index (sections 5.2, 5.11 and 5.12). The [job index rollout status](job-index-rollout/README.md) tracks the open screening budget and matching review.

## 1. What the product has to deliver

Rolewatch serves people looking for work beyond their local market. It should surface openings they would otherwise miss, verify each one at its source, and explain whether they can realistically take the job, so that deciding to apply does not require reading every description from scratch. [Product vision](../PRODUCT.md)

Four separate questions sit behind that outcome, and each belongs to a different stage:

| Question | Stage that answers it | Evidence available |
|---|---|---|
| Is this title worth reading? | Title triage on workspace candidates | Title and Search Brief |
| Is this an active opening from this employer? | Verification | ATS record or first-party page |
| Should this verified opening stay visible? | Full-posting screening | Full description, source facts, every saved setting |
| Is it worth recommending, and what remains to confirm? | Assessment and inbox | The same evidence plus profile facts and first-party research |

Whether the person ultimately applies is a fifth outcome that no stage decides. Treating one answer as a proxy for another has been the most expensive source of confusion so far. A title can deserve a full read and the person can still skip the job after reading it, and both decisions are correct.

## 2. Requirements

Every decision in sections 3 to 7 follows from these requirements.

### 2.1 The search starts from the work the person wants

The user supplies the work they want to own through target responsibilities, skills, example titles, and preferred companies, and adds a short list of things to avoid. The system must work with a sparse or empty avoid list. A customer success role is off-target for a data engineering brief even when the user never mentioned customer success.

Each stage applies that same intent to the evidence it has. Titles are examples that name the kind of role and widen search vocabulary. Responsibilities and skills describe the work. Preferred companies direct part of the discovery budget. Explicit avoids narrow the result. At title triage the question is whether the role could plausibly involve the target work, and ambiguous titles move forward. With the full posting, the question becomes what the person would build or own, judged once against both the wanted and the avoided work. A platform that the team supports is context. It does not establish the work the role owns.

### 2.2 Every saved setting is checked against a posting fact

No setting is optional. Each hard setting is compared with one named fact on the posting, by one rule in code, at the earliest stage that can supply the fact. A setting the user leaves empty adds no restriction. A test fails when a saved setting has no fact and rule in this table. [Posting facts](#32-posting-facts) · [The funnel](#33-the-funnel)

| Setting | Posting fact | Rule | Earliest source of the fact |
|---|---|---|---|
| Blocked employers | `employer` | Exclude. | Board |
| Posting languages to exclude | `language` | Exclude when the posting is in a listed language. | Posting text; the board label when the text is too short or split between languages |
| Employment type | `employment_types` | Exclude when the types are stated and none is allowed. | Board, description |
| Salary minimum, currency, and period | `pay` | The minimum is saved as a yearly amount; the period setting only changes how the app shows it. Exclude when every range that applies to the candidate's market, in the saved currency, has a yearly maximum below the minimum. A monthly range counts twelve times its maximum. A bare `$` reads as US dollars, the most it can be worth, so such a range can fall below a US dollar minimum but never confirms one. A range in another currency or another period, or an ambiguous one, is shown and stays unverified. | Board, description |
| Work arrangements | `work_options[].mode` | Keep only the options whose mode is allowed. Exclude when the modes are stated and none remains. A posting that names worksites in known countries and never offers remote work has no remote option, so a board that lists only `Pune, India` excludes a remote-only search. A place counts as in a known country only when it says so plainly: a place with leftover remote wording (`100% Remote, Brazil`), a US state named like a country (`Atlanta, Georgia`), or a place naming another country than the board's single country field is in no known country, so it never rules a posting out. An employer's stated working model, such as "We operate on a hybrid work model", states the role's mode even inside a benefits list, unless the posting gives the role another mode. A pay tier label such as `U.S. Remote: $100,000` states pay, not a mode. A mode stated in the same sentence as an amount, such as `Fully remote within Brazil (salary $100,000)`, or under a heading of pay alone, such as `Salary Range`, may be either, so it is an uncertain option: it keeps a posting visible with a flag when its mode and hiring area could fit the search, and is otherwise left out. It never rules a posting out, never clears the location flag, and never appears in the card's location. An empty selection allows all three. | Board, application, description |
| Residence country | Hiring area, required location time zone, and residency requirements | Exclude only when every remaining work option rules out the residence. Keep each option's mode and place together. A stated hiring area takes precedence over one inferred from an application question. An otherwise unplaced option can inherit the board's places only when all listed places resolve to known countries. A mode the description mentions with no area, such as `Flexible / Hybrid / Remote` beside the board's `Hybrid, Pune`, inherits them whatever mode the board gives those places. A remote option the board lists itself does not. For hybrid and on-site options, use known worksites when the hiring area is unstated. Use a required location time zone to narrow an overlapping area. Flag a disjoint area and time zone as conflicting when either admits the residence. If both rule it out, exclude the option. Office addresses, travel and working-hours overlap alone do not establish where the employer hires. A location inferred from a title can keep an opening visible with a flag. See [board parsing examples](../server/tests/unit/test_board_facts.py) and [eligibility cases](../server/tests/unit/test_eligibility.py). | Board, application, description, research |
| Work authorization in other countries | `application_requirements` of kind `work_authorization`, `citizenship`, or `sponsorship_declined` | A posting or application that asks about authorization, a visa, sponsorship, or citizenship for a country hires in that country. That country becomes the hiring area of every work option whose hiring area no source states, including a remote option, and the residence rule then applies to it, with the saved permissions counted as allowed countries. A question about the right to work in any of several countries hires in each of them. A question about living in any of several countries works the same way, and so does a country question whose options are a closed list. The requirement excludes only through those hiring areas, and the exclusion is recorded under work authorization. Citizenship and work authorization stay separate facts. | Application, description |
| Local payroll | `local_payroll_only` | Exclude when the role requires local payroll with no contractor route and the setting is on. | Description |
| Employer headquarters regions | `employer_hq_country` | Exclude when the country is stated and outside the selected regions. A worksite, a regional headquarters, a registered office, an incorporation, a legal entity or a billing address does not establish headquarters: the quote must state a home base. | Research |
| Target seniority | `role_level` | Exclude when every stated level is below the lowest target level. A higher level, or none stated, passes this check. In a title, "Associate" before a role and a "I" after it count as entry, and a "II" after it as mid, unless the title has a level word such as "Senior". The rank step also reads the target levels with the description, and the card marks a level match. | Job title, description |
| Mandatory duties the user declines, such as on-call | Full description | The fit step matches each stated duty against the declined list. A mandatory match excludes an otherwise strong match. | Description |
| Skills the user marked as missing | Full description | The fit step matches them. An explicitly required missing skill is flagged on the card and sets requirements fit to gaps. It never hides the opening. A preferred skill, or one the résumé is silent on, becomes a question. | Description |
| Target responsibilities, skills, and work to avoid | Full description | The fit step judges whether the work the role owns is the target work. A skill can be broad, so the main job must also be one that a target title names, whatever the posting calls it. Exclude only when it is clearly different or is avoided work. Mixed roles stay visible. | Description |
| Languages the user speaks, from the profile | Full description | The fit step matches them against the profile. Exclude when the posting requires a language at a level the profile explicitly contradicts. A language the profile omits, or a requirement with no level, becomes a question. | Description |
| Target titles | Title | Title triage, search vocabulary, and the kind of role the fit and rank steps judge the main job against. Never a filter by exact match. | Board |
| Companies to cover | `employer` | A named company goes to source discovery, which looks up its careers source; a board the user gives is registered at once. The crawl reads either with every other source, and their openings reach screening even when they rank below the cutoff. | Board |
| Profile facts | None | Ground every claim about experience in user-confirmed facts, in the fit step, profile questions, and skill analysis. | Profile |
| Decisions and skip reasons | None | Guide later searches and locate benchmark cases. An employer rejection says nothing about whether surfacing the job was right. | History |

When two sources state different hiring areas for the same option, the option is ruled out only if every stated claim rules it out. Otherwise the opening stays visible with the disagreement shown. Two readings settle such a disagreement. An area only a description passage states must be an invitation to apply from there: a perk such as "work from anywhere" or a company slogan widens nothing. And the countries an application form accepts applicants from narrow an area they overlap, so an ad open to Latin America whose form offers only Argentina and Mexico hires in those two. A form list never opens an area the opening leaves out, since one form can serve openings for several countries. A hiring area implied by an authorization question yields to one the posting states outright. A remote option with no stated hiring area, no such question, and no board places in known countries stays visible, with the reason shown. An `onsite_attendance` requirement means the posting has no remote option, and only regular attendance is one: in-person work on a schedule of at least one day a week, or a Workable page whose workplace field says on-site. Occasional events (work weeks, gatherings, interviews, travel, client visits), attendance that applies only to some applicants or is optional, and questions asked only for information are not requirements. A location whose mode no source states is a worksite of the posting's office mode when hybrid or on-site is the only mode it states. A remote job title with no place, such as "Analyst (Remote)", is an uncertain remote option that takes the board's places: it can keep a job visible with a flag, never hide one. A preference such as "candidates in the US are preferred" never sets a hiring area. A `relocation` requirement is shown under Things to confirm and never excludes on its own.

A promise that employees can work from home establishes a remote option. The hiring area
comes from the vacancy's location fields, including secondary locations. A global company,
distributed team or flexible-work benefit cannot expand that area. When the posting explicitly
invites applicants for this role from a region that includes a listed remote worksite,
the stated hiring region takes precedence over the country inferred from that site.
Independent restrictions and conflicting areas still count.

An unfamiliar arrangement leaves the mode open while a known country still counts. Each remote
alternative counts. A country prefix cannot rule out an unresolved alternative. A standalone
`Location` field naming a country supplies geography even if the description states no arrangement.
A complete list of Greenhouse offices can place an otherwise unspecified job. Explicit job fields,
residency language, named countries or regions in the description, and separate remote offers take
precedence. Pay sections cannot set a hiring area. Multiple job location fields list alternatives.
A generic office mentioned alongside remote work in prose supplies no remote hiring area.
Screening and the card use the same evidence when a remote option inherits the board's places.

### 2.3 Evidence decides exclusions

A verified opening is screened out only when the posting or a first-party source establishes a conflict with a saved setting. When the deciding fact is unclear, the opening stays visible with the question listed under Things to confirm. Each exclusion records the criterion, the exact passage, and the profile fact or setting it contradicts. Evidence of a good fit can never justify an exclusion.

Hiring terms are evaluated as complete work options. Remote eligibility, office attendance, time-zone rules, authorization, employment terms, and pay stay attached to the option they describe, so that a Latin America label is never paired with a hybrid-only schedule and a U.S. pay band is never credited to a Brazil-based contractor.

An unknown records whether the fact is unstated or unread, and why. An unmet need to place a named worksite can hold the job out of the inbox as `location_unread` when no other option keeps it visible. An unspecified hiring area can remain visible under Things to confirm. A location reading that quotes text the posting lacks holds the job as `location_unverified` when what it reported could fit the search. Otherwise the exclusion another source states stands.

While a recheck is queued or running, the inbox hides a previous assessment marked `location_scope=unknown`.
For older results without that field, it checks the saved list of unresolved location criteria. Confirmed results and manual restores stay visible. Cancelling
the recheck restores the previous result. Saved application decisions stay in their queues.

A failed read, an exhausted budget, or a provider outage is never evidence against a job. Completed work is saved, the remaining question is shown, and deferred checks resume when capacity returns. A description that failed to read leaves an exclusion it could overturn as a question. When the read reported options but a quote failed, only those options can overturn it. One a spending limit deferred overturns nothing, so a clear conflict another source states, such as a board's `Remote (Ukraine)`, still hides the job.

### 2.4 One decision structure for every engine

Adapters and models produce evidence-backed facts about the posting. One shared policy in code applies the saved settings to those facts, chooses the exclusion reason, and decides what reaches the inbox. A step that reads facts from a posting never receives the user's settings or profile and never returns a verdict such as eligible or excluded. The same facts and the same settings therefore always give the same decision, and a fact is read once for every user. Ranking orders only the openings screening keeps, so a strong fit never erases a confirmed conflict.

Screening receives the same posting fields from every source and never branches on where a posting came from. Any engine that takes part in screening extracts the same kinds of evidence and hands them to that policy. A second engine must not grow its own rules. The screening route also has to deliver everything the inbox depends on: Recommended, profile questions with reassessment after an answer, and first-party research for unresolved eligibility.

### 2.5 Replacing a model or provider

A replacement is scoped to the one workflow that earned it. Every other workflow keeps its provider and its behavior, and a lower bill caused by searching fewer sources counts as lost coverage. Before a replacement ships, the benchmark must show quality, latency, and all-in cost for that exact workflow, run through the route production will run, with the full feature set intact. Each choice is a named, reversible setting owned by the workflow it changes.

No engine assignment is final. Results for one model version do not settle the next, so every step must be able to move between Luna, Jev, or a later engine by changing that step's setting, with no refactoring of other steps, and be benchmarked before and after.

### 2.6 Benchmarking

Each AI step can be benchmarked separately, so that changing a batch size, a prompt, a cutoff, or a model for one step produces a before-and-after scorecard for that step without rerunning the others. A change to routing also requires a composed benchmark of the whole route.

Speed, cost, and accuracy appear on the same scorecard, together with the downstream work a step creates. A filter that is cheap per call and forwards hundreds more titles is expensive. A candidate cannot win by timing out on hard cases, skipping a source, or answering unknown.

Quality, cost, and p95 latency each have limits. A new default must also deliver a measurable gain. A marginal quality loss is acceptable for a large cost saving. A cost saving that causes a real quality loss is rejected. The impact of a change is known before it merges. [Impact gate](#76-impact-gate)

Labels come from real history. The saved applications, skips with reasons, restores, and screened-out openings identify cases worth labeling, and each label states which stage question it answers. The process has to fit a one-person development loop: deterministic checks on every pull request, paid comparisons on demand from trusted code with a hard budget, and manual review focused on blind title labels, consequential disagreements and sampled agreements.

### 2.7 Code structure

Each behavior has one owner. A change is designed as if it were being written for the first time, with superseded paths, settings, and tests removed in the same change. Layers and options exist only for a current requirement. Tests stay proportionate to the change and verify behavior through the normal entry point, including with existing data. [Repository rules](../AGENTS.md)

### 2.8 Tooling

Maintained frameworks replace hand-written plumbing wherever they fit: LangChain for typed model calls, LangGraph for conditional workflows, Jev for narrow decisions over supplied evidence, and Exa for search and first-party retrieval. Each provider is used the way its documentation recommends, and a framework is adopted only when it removes code or adds a capability the benchmark needs. [Tooling](#6-tooling)

### 2.9 Operations and privacy

Every paid call reserves budget before it runs and records usage afterward, per workspace and per provider. A screening budget or billing hold is visible in the inbox matching status and the admin panel; a deferred shared embedding budget shows only in the worker log. Neither hides a verified opening. Capacity is sized so that title triage and new openings are not starved by a backlog, and discovery uses the search budget that the measured yield justifies.

Résumé text, prompts, and private decisions stay in the workspace. Reports, logs, CI artifacts, and third-party traces carry decision fields and public posting quotes only. Paid evaluation keys run on trusted code with their own spending caps.

## 3. Pipeline and boundaries

Source-specific code ends when a posting is read into the index. Everything after it works on the same posting and its facts and never asks where they came from.

```text
crawl ──► index (openings + facts) ──► match ──► funnel ──► inbox
 (per source)  (one shape, shared)    (per workspace, source-agnostic)
```

| Stage | Job | Varies by source |
|---|---|---|
| Crawl | Read every registered source, map each record to the standard posting and its board facts, and keep one opening per job. ATS adapters read boards, schema.org markup reads employer sites, and feed readers read employment services. | Yes |
| Index facts | Save board facts, a description location read, and an embedding once per posting version for every workspace | No |
| Match | Rank the open index against the brief, check saved facts against the settings, and cut to the screening budget | No |
| Funnel | Fill in the facts a setting needs, cheapest first, and decide after each stage whether the opening stays | No |
| Inbox | Rank, explain, and collect decisions | No |

### 3.1 Publishers and aggregators

An ATS board is a first-party publisher, so a record on the employer's board is the opening. An aggregator republishes other employers' jobs, so its ad is never the opening. The index keeps an aggregator's ads as leads that point at the employer's own posting, and a requisition on an aggregator's own ATS board, such as Jobgether's Lever board, is rejected. A public employment service is the publisher only when no employer posting exists. Per-user search once queried Jobgether and Hacker News Jobs directly. In the 30 days before the cutover they added 7 and 44 verified openings out of more than 4,000, and every board they pointed to was already registered, so neither has its own reader.

Before the harvest registers a site outside the ATS boards, it samples up to `jsonld.EMPLOYER_SAMPLE` postings. A site where no one employer has at least half of them is an aggregator, decided in code. Any other site gets one model read (5.13), because a job board can put its own name on all of them. The verdict is stored once per site, in `sources.aggregator`, and a sitemap found later on a registered site keeps it.

### 3.2 Posting facts

Every posting carries one typed record, `PostingFacts`, with one field for each fact that a saved setting is checked against. The record describes the posting only. It holds nothing about a user, so it is stored once per posting version and reused by every workspace and every recheck.

| Field | Holds |
|---|---|
| `employer` | The hiring company's name |
| `language` | The language the posting is written in |
| `employment_types` | Full-time, part-time, contract, temporary, internship, volunteer, or other |
| `pay` | Each published range: minimum, maximum, currency, period, and the market it applies to |
| `work_options` | Each way the role can be worked: `mode` (remote, hybrid, or onsite, or none when a board names a location without saying how it is worked), `hiring_area` (countries, or anywhere), `worksites`, `attendance` terms, and `located_utc_range` when the role requires living inside a time-zone range |
| `application_requirements` | Each requirement the posting or its application states: `kind` (`work_authorization`, `citizenship`, `sponsorship_declined`, `residency`, `relocation`, or `onsite_attendance`) and `country` |
| `local_payroll_only` | Whether the role requires local payroll with no contractor route |
| `employer_hq_country` | The employer's headquarters country |
| `role_level` | Entry, mid, senior, or staff and principal |

Each field is a fact with a state and its claims:

- **State.** `stated`, `unstated` when every source that could state it was read and none does, or `unread` with a cause: `no_reader`, `read_failed`, `deferred`, or `not_run`. A failed location read also keeps the options it could not verify, which are never evidence or shown.
- **Claims.** Each claim has a value, a source kind (`board_field`, `application_form`, `description`, or `research`), a reference to the exact field, question, or page, and the quoted text. Claims from different sources are all kept, so the policy sees a disagreement and decides it by rule.

A board adapter resolves conflicts inside its own payload, such as a generic remote flag next to an employer field that says hybrid, and emits one board claim. A source-specific correction belongs in that adapter.

### 3.3 The funnel

Screening is a funnel of fact stages ordered from cheapest and most certain to most open-ended. After each stage, one function in code, `check`, compares the facts read so far with the saved settings. It returns an exclusion with its criterion and evidence, or the list of facts a setting still needs. The next stage runs only for openings that are still in and only when it can supply a needed fact. An exclusion is final when it is made: a stated board field, such as an employer-entered applicant-country list, decides without waiting for prose that might contradict it. Block 5b measures how often a later source contradicts an earlier exclusion, and a material rate moves that fact later in the order.

```text
board facts ─► check ─► application facts ─► check ─► description facts ─► check ─► research facts ─► check ─► fit ─► rank ─► publish
                 │                             │                             │                          │
                 └─────────────────────────────┴──── excluded ───────────────┴──────────────────────────┴──► publish
```

| Stage | Supplies | How | Cost |
|---|---|---|---|
| 1. Board facts | Whatever the board publishes as fields: employer, language, employment, pay, modes, worksites, applicant countries | Adapter code | Free |
| 2. Application facts | Requirements the application form asks about: authorization, visa, citizenship, residency, relocation, attendance. On Workable, also the workplace its feed leaves out | A form reader per board, then one narrow classification of the questions | A free read and one small model call |
| 3. Description facts | Work options, application requirements, employment and payroll terms, pay, employer headquarters, and role level | Separate location and detail reads, with every quote checked in code. When a description passage alone keeps an opening every other source rules out, `location_invitation` asks whether it invites applicants | Up to one model call per read and posting version, shared by all users |
| 4. Research facts | Headquarters when an employer-location preference needs that fact and the posting leaves it open | First-party retrieval | Paid, and rare |
| 5. Fit | Whether the work is the target work, declined duties, missing skills, required languages the profile contradicts, the fit narrative, and at most one profile question | A model step that receives the description, the brief, and the profile | The largest call, on the fewest openings |
| 6. Rank | How much the person would want an opening fit keeps, 0 to 100. A score below `MIN_PREFERENCE_SCORE` screens it out, and the rest orders Recommended together with title closeness | A small model step that receives the start of the description and the brief's titles, work, avoids and target levels | Under half a fit call, only on openings screening keeps |

Stages 1 to 4 read the posting and never see the user. Stage 5 is the only step that reasons about the user. It reads the whole description for responsibilities, qualifications, and candidate language requirements. In a previous test, supplying extracted statements in place of the full description kept 79 of 95 good openings versus 80 with the full text. The extracted statements omitted some duties and skills that lacked a required or preferred marker.

In the December 1 snapshot, under an earlier and more aggressive location policy, 56% of 41,696 completed assessments ended at the eligibility stage without a model call and 30% ended on different primary work. 99% of those assessments came from one workspace, so the shares describe one user's settings. Boards filled the workplace field on 33% of 19,073 postings and an applicant-country field on under 1%, and 84% of postings were on Lever, Greenhouse, or Ashby, whose application forms are public. Those numbers set the order above: location facts first, from fields, then from the form, then from prose. A December 8 rerun on 7,039 screened postings in 19 workspaces, 5,749 of them from one workspace, found contradictions among board exclusions with a saved description citation. The form and description comparison measures the availability of location signals and leaves their order provisional.

A board settles a location for free when each offer has a hiring area or known worksite countries and no option is uncertain, unread or inferred. A mode in the description always triggers a read. For complete remote offers, the reader also checks a passage that mentions applicants or hiring alongside a named region, since the invitation can be broader than the board location. With no label or offer, the description alone can trigger a read. When needed, `description_location` reads the labels and description passages together. It always sees the title for context and the passages around mode and place words. A fully placed board offer uses low effort, one neighboring sentence or line on each side of a mode, and no extra introduction. This also applies when there is a board label and neither title nor description names a recognized mode. Otherwise the reader uses medium effort, two neighbors and the opening 800 characters. A title only affects how much context to read. It cannot establish a hiring restriction. It receives no profile or account data. Each work option quotes its mode or location. The reader identifies the countries in the quote, distinguishes a worksite from a hiring boundary, and cites any separate area or residence time-zone statement. Hiring areas contain country codes, a supported region or worldwide. Code verifies the evidence, maps the codes and keeps partial lists open. Once a read places the job, its options replace any board offer whose place no rule reads. An offer that states a mode is replaced only when the read states a mode too. An offer the rules read whole, such as a bare remote label, stays beside the reader's options, and so does one in an unfamiliar arrangement such as Workday's `Flex`, which can include remote work. A question about permission to work in one country cannot close an incomplete list of hiring countries. A nationwide offer without an identifiable country stays open.

The Workday crawler supplies missing requisition evidence before screening. Incomplete Workday versions wait for collection outside the code location check. Only `description_location` interprets hiring areas from posting text. Employer research can supply headquarters only.

The [index location check](OPERATIONS.md#index-facts) settles what code can read.
The first screening that reaches a posting whose location still needs a read
calls `description_location` before the detail reader. Scheduled screening
uses Flex pricing. Screening a person is waiting on uses standard pricing.
If the location read and board facts rule out the opening, the description
stage ends without a detail call. In six days of December 2026, searches reached
4 to 10% of the open index, so buying location reads up front would have paid
for many that no search used.

The title, public board labels, clipped description and whether the board fully
places the job determine one shared read key. The board refresh records the key
so matching can find the saved answer without loading the text. Identical inputs
share one saved answer per step across versions and workspaces. Matching uses
these saved location reads without calling the location model. See
[index matching](#511-index-matching).

The detail reader asks for application requirements, employment and payroll terms, pay, employer headquarters, and role level. It saves them separately by title and description. The index can request application restrictions for a remote offer with an open hiring area. Screening fills missing detail reads. The detail read runs at low reasoning effort, which read the same facts as the default on the labelled cases and on 200 production postings, at about a third less output. Research searches Exa with the `instant` type, which found first-party pages for as many postings as `auto` at $0.004 against $0.007 a search (2026-12-13). Code detects the language of the posting separately for posting-language exclusions. Application facts have their own reader and key. Every saved read serves all workspaces.

## 4. Conventions every step follows

These conventions make each step separately callable, attributable, and tunable.

1. **A step is a function with a typed input and a typed output.** It takes a plain payload, returns a Pydantic result plus any issues, and does no database work. The worker or API endpoint that calls it owns loading, saving, and recovery.
2. **Every paid call carries a step name.** The three provider functions, `invoke_openai`, `exa_client.post`, and `jev.evaluate`, take a required `step`. The name goes on the usage event with tokens and dollars. The cost ledger stays keyed by workspace, day, and provider, since budgets are enforced per provider.
3. **Provider calls can be observed, recorded, and replayed at those three functions.** A benchmark sets an observer that captures each request digest, reply, usage, cost, and latency, or answers from a saved reply. Production sets none.
4. **Each step names its model and parameters as module constants.** Batch sizes, cutoffs, context windows, and budgets have names, and a step that shares a module with another step has its own model constant. The benchmark overrides them by name.
5. **A step table lists every step with its prompt, schema, model, and parameters.** A committed digest per step fails the build when any of them changes, which is the signal that the change needs a scorecard. [Impact gate](#76-impact-gate)
6. **Settings map to facts in one place.** `criteria.py` declares which posting fact and rule each saved setting is checked against, and which settings each model step receives. A test asserts that every setting appears in the table in section 2.2 and that no fact step receives a setting.
7. **Criterion wording lives in one table.** Each rule has one text that both the generative prompt and the Jev question are built from.
8. **Failures follow two classes.** A failed model call in a fact stage other than research, or in `fit`, or a failed confirmation of a fit exclusion, retries or defers the assessment with the existing attempt limit, so an exclusion is never applied or dropped on a guess and an outage never publishes unscreened openings. A fact is marked `unread` with `read_failed` only after that limit, or when a free read such as an application form fails. A failed optional check, which covers research and its follow-up read, keeps the completed result. Every such failure is saved as a named issue and shown on the run.
9. **Every step can change engine without touching another step.** A step's contract is its typed input and output. An engine is one function that fulfils that contract with a generative model, a Jev request, or code. Grounding and policy run after the engine on its typed output, so every engine gets the same checks.
   - A step with more than one engine keeps them in a small mapping in its own module and names the default in one constant, such as `SELECTION_ENGINE`. Trying a new engine means adding one function and one entry, then running the step's target with `--set`. Callers and other steps do not change.
   - A generative step changes model through its model constant, which holds a LangChain model string, plus a pricing row. A model from another provider also needs that provider's package, a ledger name, and a daily limit, added once in `paid_usage.py` when the first such model is tried.
   - A step with one engine has no mapping until a second engine is tried.
   - Changing a default keeps the previous engine selectable. Each selectable engine has a committed recording of the step's panel, so CI shows it still runs. The owner retires an engine explicitly.
10. **Fact steps are about the posting and are stored with it.** A step that reads facts takes the posting alone and returns claims with quotes. Its result is saved under the relevant posting inputs and the step digest, so a recheck after a settings change makes no model call, and two users never pay for the same read.
   - A step's digest covers what its model receives and how code grounds the reply. A setting that only routes or carries the request stays out of it: the stage order is gated on its own as `screening_route`. When such a ref leaves a step, `ai_steps.SAVED_AS` keeps the digest the step's saved reads carry, so the cleanup buys nothing. The location step's word lists stay in its digest, because they choose the passages the model reads.
   - A description step also saves the model's reading under its reading digest, the step digest without the refs in `ai_steps.GROUNDING_REFS`. A change to those refs alone, such as a new country name, grounds the saved readings again in code and buys no read.
   - A change to what the model replies appends the digest it replaces to `read_reuse.KEPT`, with a `text` pattern naming the postings it reads differently, or none when it reads every posting the same, such as a change that only drops reply fields. A carried reading keeps only the fields the current reply asks for. Every other posting keeps its earlier read, and only the matches are read again. A change that every posting must face empties its step's entries. An entry is deleted once no open posting has a read left to carry (`read_reuse.uncarried`). Only compatible detail reads can carry saved facts without a raw reply. The joint location reader requires the same title, board labels and description.
   - The index carries earlier location reads in its hourly code check, and earlier detail reads of open postings in the same pass, since matching reads detail facts at the current digest. Screening carries one before it reads.
11. **The same input gives the same decision.** Decisions are made by `check` in code. A benchmark runs each case three times, and a case whose decision differs between runs fails.

## 5. Step contracts

Each step has a contract, the structure that implements it, its benchmark target, and the parameters to tune first. The engine named in each structure is today's default. Convention 9 keeps it replaceable.

### 5.1 Title triage

**Contract.** Triage checks distinct titles of ranked and covered candidates without a reusable assessment. Applied jobs can still enter triage. The model reads the Search Brief and uncached titles. Generic and adjacent titles pass.

**Structure.** One request carries all unseen titles, and the workspace saves the decisions. An unusable reply or a provider billing refusal passes the undecided titles through. A local spending limit defers them.

**Benchmark.** Replay complete unseen title batches captured before filtering. Score a seeded sample labeled from the title and saved brief alone, blind to either route's decision. Count review-worthy titles dropped and clearly off-target titles forwarded. Audit a random sample of drops from either arm against the original descriptions, including titles both dropped and titles with no saved posting. Report confirmed opportunities lost and unreadable descriptions separately. Charge forwarded titles for detail reads and assessments. On the four-board replay, 364 extra forwards implied roughly \$0.84 downstream against a \$0.009 difference in triage cost.

**Parameters to tune first.** Batch size, the brief projection, prompt examples, and cache key contents.

### 5.2 The job index crawl

**Contract.** One crawl reads every registered source into `rolewatch_index` for all workspaces. Boards are read in the two daily slots; slow sites and Workday read in rolling runs that stop at the next slot and continue with the sites they left unread. A posting becomes an opening keyed by its identity keys, and a content change becomes a new version. An opening closes only after a complete read of every source that listed it leaves it out. A failed or partial read closes nothing by absence. A board that loses most of its openings keeps its last known state until a later complete read confirms the same omissions. A change feed reporting a mass removal pauses for review. A detail page the source confirms gone can close its posting. A partial Workday read can do this for a saved page when the listing was complete and it found no live or unread alternate for the requisition. An application a workspace tracks through the index shows as closed when its opening closes.

**Structure.** Code only, except dedup (5.10), the description location read (3.3), and embeddings (5.11). Workday reads in a rolling run of its own. Each source has its adapter, and every adapter emits the same posting and board facts.

**Benchmark.** The weekly `index_coverage` audit samples fresh postings from an outside search engine by country and job family and reports the share the index holds, by source kind. `index_coverage --build licensed` scores a licensed job-data sample the same way. The weekly audit's misses feed source discovery (5.12).

**Parameters to tune first.** Crawl cadence, per-source concurrency, and the Workday rolling pace.

### 5.3 Companies to cover

**Contract.** A company the user names under Companies to cover is a source to read, not a separate search. Source discovery looks it up first when no registered source names it, and the crawl reads the source it adds. When a lookup finds nothing Rolewatch can read, the list asks the user for the careers page; a supported board they give is registered and read by the next crawl. Its openings face the saved settings like any other, so covering a company never widens or narrows them (5.4).

**Structure.** `discovery_store.uncovered_companies` lists named companies that no active source names. Source discovery reads the board or site a lookup returns before it registers it, and an employer whose lookup finds nothing waits `EMPLOYER_BACKOFF_DAYS`, doubling each time.

**Benchmark.** Covered by `source_discovery` (5.12).

### 5.4 Openings of covered companies

**Contract.** [Covered openings](ARCHITECTURE.md#covered-companies) get the
same title triage and screening as ranked openings.

### 5.5 Posting screening

**Contract.** A standard posting, the saved settings, and profile facts go in. A decision comes out with the outcome, the deciding criterion, the claims that support it, each unknown with its reason, the fit narrative, at most one profile question, and the issues that prevented any check.

**Structure.** One LangGraph graph is the funnel in [section 3.3](#33-the-funnel). The worker and the benchmark invoke the same object. Each fact stage is a node that adds claims to `PostingFacts`. After each one, the `check` node routes to publish on an exclusion, to the next stage that can supply a needed fact, or to `fit`.

- `check` is the only place a hard setting is applied. It is pure code and calls no model.
- A fact stage's result is saved with the posting version, so it runs once.
- `fit` handles what needs judgment about the user: target work, declined duties, missing skills, required languages the profile contradicts, the narrative, and the question. A proposed exclusion from `fit` is confirmed against its quoted statement before it applies.
- `fit` sends the account's brief and profile in their own instruction message ahead of the posting, so the provider caches them across the openings one account screens: on the decision set a call read about 5,200 of 6,300 input tokens from the cache instead of 1,800. It runs at low reasoning effort. Together they cut a fit call from $0.00146 to $0.00051 at gateway prices and its p50 from 11.7 to 4.2 seconds (2026-12-15). Reading the profile first moved a few judgment calls near the avoid list in both directions, which the owner reviewed before it shipped.
- `rank` scores each opening `fit` keeps, 0 to 100, for how much the person would want it, from everything the brief says they want: the kind of role the titles describe, the work, the avoids, and the target levels. Declined duties stay with `fit`, which needs a quoted, confirmed requirement. Recommended fuses that score by rank with title closeness. A score below `MIN_PREFERENCE_SCORE` screens the opening out under the `preference` criterion. An opening with no score stays visible, and the signed-out preview only orders by the score. On the owner's decisions (2026-12-24, 66 good and 124 declined openings shown before), judging the main job against the titles, a cutoff of 30 and the title rule for listings with no job left 66 good and 92 declined ones, and declined openings of the wrong work fell from 34 to 14. Every cheaper stage runs first, so only kept openings pay for it. Screening's verdicts (strong or plausible, requirements, location, pay) are badges on the card. On the owner's decision set (2026-12-15, 75 good and 143 declined visible openings), the earlier sort by those verdicts put a good opening above a declined one 0.52 of the time, chance level, because most visible openings tie on the same verdicts and recency decided; this score reaches 0.74 (0.74 against the 133 that screening rated strong or plausible) and puts 6 to 7 good openings in the top 10 instead of 3. Title closeness is the `pg_trgm` similarity between the title and the nearest target title, read in the inbox query with no model call. On two later runs over the same decisions, fusing it in raised that figure from 0.70 to 0.73 and from 0.67 to 0.72, a gain that held in 87% of resamples, with about as many good openings in the top 10 and 25 as before. Embedding similarity did no better than a further 0.01 and would need stored vectors. The bench orders openings the same way. Adding the owner's past decisions as examples changed nothing, and free signals for avoids, level and pay carried no signal or the wrong one.
- Each stage is one step with its own engine constant, so a stage can move between Luna, Jev, or code without touching another.

The signed-out preview retrieves openings by target titles and reserves three of the first
12 screening slots for additional openings ranked by titles and focus areas. Both queries
share one embedding request and the index ranking time limit. The fit step can keep related
openings with a concrete overlap in skills. The preview's rank call judges the work the
opening owns, orders supported target roles ahead of other roles, and supplies a short
reason when the main duty can be verified in the posting. Adjacent roles can fill the
remaining cards.

The preview screens and scores the first 12 matches in four shared slots.
It checks deeper in the ranked pool only when fewer than three checks completed and
kept an opening. If a fit check fails, its flagged draft can fill an empty slot after
completed checks. The preview returns its best available cards by the response deadline,
and an unscored card follows the scored cards, with checked locations first among unscored cards.

**Benchmark.** One target per fact stage, one for `check`, one for `fit`, and the composed `screening`. The composed run over the decision set also reports the ranking (section 7.4).

| Target | Dataset | Quality measures |
|---|---|---|
| `posting_facts_board` | Saved board payloads with expected facts | Facts missed and facts wrong, per field and per board kind |
| `application_facts` | Saved forms with expected requirements | Requirements missed, requirements invented, forms unread by cause |
| `description_location` and `description_facts` | Postings with expected facts and accepted quotes | Per fact: missed, wrong, ungrounded quotes dropped, and agreement across three runs |
| `eligibility_check` | Hand-written facts and settings with the expected decision | Every rule in section 2.2 with a case that excludes and a twin that stays |
| `screening_fit` | Facts, briefs, and profiles with fit labels | False drops and missed conflicts by criterion, question warranted or not |
| `screening` | Panel, challenge set, incident set, and a fresh sample | False drops, missed conflicts, share of visible openings with an unknown and why, share excluded without a model call, cost and latency by stage |

The incident set holds a synthetic rewrite of every posting that reached an inbox wrongly, each with a twin that must stay visible.

**Parameters to tune first.** The order of stages 2 and 3, whether extraction is one request or one per fact group, the engine for each fact stage, and whether `fit` reads facts or the description.

### 5.6 Inbox and profile questions

These are product contracts over the screening result, checked through the worker and the API with replayed provider replies. The checks cover which openings qualify for Recommended, whether evidence renders, whether a question was warranted, whether a saved answer rechecks the openings waiting on it, whether a human decision survives reassessment, and what the user sees after a failed or deferred check.

### 5.7 Résumé import

**Contract.** Résumé text goes in. Proposed roles, responsibilities, skills, education, certifications, and languages come out, each present literally in the document, for the user to confirm. Nothing enters the profile without confirmation.

**Benchmark.** Target `resume_extraction`, on annotated synthetic résumés in varied layouts. Grounding already blocks invented text, so the measures are field recall, duties attributed to the wrong role, the share of model output rejected by grounding, and latency.

**Parameters to tune first.** Model, reasoning effort, and input segmentation for long documents.

### 5.8 Search suggestions

**Contract.** The saved profile and an optional direction in the user's words go in. Editable titles and responsibility statements come out. A suggestion enters the brief only when accepted.

**Benchmark.** Target `search_suggestions`, on paired synthetic profiles with different directions. The output has no exact reference, so Jev judges whether each suggestion follows the direction and whether the profile supports it. Code scores copies of past titles, duplicates, and latency.

**Parameters to tune first.** Prompt examples and which profile sections are sent.

### 5.9 Application skill analysis

**Contract.** Postings the user applied to and confirmed profile facts go in. Quoted skill requirements come out, each classified as documented, partial, or missing against cited facts, with a suggestion. Application status is untouched.

**Benchmark.** Target `skill_analysis`, on synthetic postings with known skill mentions and fact IDs. The measures are skills found, required against preferred handling, fit classification, unsupported claims, and whether a batch returns every posting.

**Parameters to tune first.** Batch size, model, and reasoning effort.

### 5.10 Index dedup

**Contract.** A new index opening and its employer's older openings go in. At most one older opening that is the same opening comes out, with the evidence for the merge. Exact identity keys already join most repeats. This step catches the rest: one employer on two boards, a feed item and its employer posting, and a repost with a new ID. Two different openings merged is the primary error. A duplicate left separate is the secondary error.

**Structure.** Each opening is signed once per current version: its employer's registry key (`employer_names.employer_key`: the name without case, punctuation or legal suffix, via cleanco, so `cvshealth`, `CVS Health` and `CVS Health Corp.` meet), its role (the title without the place and mode parts a board appends, gender tags or requisition numbers; seniority stays), and the cities and countries its title and board facts name. The registry (`rolewatch_index.employers`) keeps each key's best name: a name the payload states beats the slug's spelling found in a description, which beats the slug. Workspaces get that name at match time; no stored posting is rewritten, so a better name creates no version. Only openings of one employer key and role whose places agree are compared (two named cities must share one; otherwise a shared country), with no board that lists or once listed both at once and no conflict between the work modes both boards state. Code decides every pair it can: the same places and the same description words in order merge; a shorter description sharing less than `DEDUP_DIFFERENT` of its words, in order (rapidfuzz LCS), stays separate. The pairs in between wait (`method='awaiting_model'`) until a search picks either opening for someone, since most of the index never reaches anyone. Luna then answers same, different, or unclear, and unclear stays separate. Every pair's verdict, method and scores go to `rolewatch_index.dedup_decisions`. A merge moves the newer opening's postings, sources, and identity keys to the older opening and records the evidence. The workspaces' jobs move with it, and one that held both openings keeps one job, the decided one first (`job_store.keep_one_job`). `index_openings.unmerge_opening` reverses the merge. Dedup runs on its own, outside the crawl: the worker starts a pass at least hourly and again right after a pass that signed or compared anything. Code first decides every opening it can, then the model is asked about the waiting ones, `DEDUP_CONCURRENCY` at a time, so slow model calls hold up no other opening. A pass stops after `DEDUP_PASS_SECONDS` or `DEDUP_MODEL_CALLS_PER_PASS` model calls and leaves the rest for the next one. Model spend counts against the background share of the daily inference ceiling (see OPERATIONS.md).

**Benchmark.** Target `index_dedup`, on a synthetic panel of cross-board copies, feed snippets, reposts, and same-template openings that differ in seniority, team, shift, or place, plus a private set of pairs from the index labeled by the owner. The scorecard reports both errors and how many pairs each band decided. The `index_dedup_pass` event reports openings checked, merged, and model calls.

**Parameters to tune first.** `DEDUP_DIFFERENT`, `index_openings.DEDUP_PAIRS_PER_OPENING`, `index_openings.DEDUP_RECENT_OPENINGS` (how far back an opening in another or unknown place is looked for), and the description characters shown to the model.

### 5.11 Index matching

**Contract.** Opening embeddings use the title and a configured excerpt of the
description, stored as half-precision vectors. Workspace query embeddings use
the Search Brief's titles and target work. Matching uses saved posting evidence
to apply the same eligibility rules as screening. Missing evidence alone
cannot exclude an opening at this step. Code leaves out a listing whose title says it collects
résumés instead of filling a job, such as a general application or a talent pool. See [index matching](ARCHITECTURE.md#index-matching)
for the scan, ranking and assessment reuse sequence.

**Benchmark.** Target `index_match` measures cosine ranking over `halfvec`, per-title
vectors, and reciprocal rank fusion with Postgres full-text search on the same
frozen index. It reports recall and labeled precision at multiple depths, query
latency, and provider spend. The private panel combines openings the owner
applied to and screened openings that stayed visible. Only the synthetic panel
and its provider recordings are committed.

The synthetic replay checks each brief's per-title dense recall at 10
against the 40% recall floor. Larger cuts can include the entire synthetic
pool regardless of order. Headline errors count missed positives and admitted
known negatives at 10. The synthetic check exercises per-title similarity.
The joined-title dense and fused results are diagnostics. The synthetic
snapshot has no confirmed-location boost. The private comparisons and paired
[matching review](job-index-rollout/idx-8-matching-review.md) retain their own
candidate cuts.

Build the board-filtered matching panel from the local database that holds the
frozen experiment. The panel freezes which openings the location, work
arrangement, and eligibility rules keep. Openings with missing board facts
stay eligible. It ranks the surviving pool at the configured description
length and counts every original positive in recall.

Run these commands from `server/` with the local evaluation database selected.

```sh
python -m rolewatch.evals.targets.index_match --build ../data/evals/index-match-filtered --filtered
python -m rolewatch.evals index_match --dataset ../data/evals/index-match-filtered/panel.json \
    --replay ../data/evals/index-match-recording --out ../data/evals/index-match-filtered-report.json
```

Pass `--workspace` to the builder when the local environment has no configured
owner. For fresh provider calls, use `--cache` with an explicit `--max-usd`.

Private reports made before this change use different input fingerprints.
To refresh a report, replay the retained cases with `--out` and omit
`--baseline`. If the effective replay settings override `index_match.RRF_K`,
rename it to `evals.targets.index_match.RRF_K` in a private copy of those
settings. Keep the original runner and artifacts together for historical
paired comparisons or replay of the retired half- and double-length cases.

The [offline backtest](OPERATIONS.md#index-matching) measures recall at each
cut and reports positives dropped by eligibility checks. A positive is an open
opening the workspace applied to, restored, saved, or hand-labeled. Dismissed
openings form a separate comparison. Report how many positives and workspaces
each figure rests on.

### 5.12 Source discovery

**Contract.** Discovery adds careers sources for named employers and looks for
openings relevant to active users' saved search preferences. The crawl verifies
and indexes openings. Each workspace still matches them using its own settings.

**Structure.** Companies users asked to cover (5.3) and employers missed by the
coverage audit come first. Discovery tries public links it already has before
paying Exa for a careers search. Unresolved employers back off for
`EMPLOYER_BACKOFF_DAYS`. The planner then receives weighted groups of target
titles, seniority, work arrangements, and residence. Each active workspace
contributes one vote across the titles that map to public role labels in the
index. The planner receives those labels without saved free text or workspace
identifiers. The planner can propose one 25-result Exa search per demand group
in a cycle. The next discovery check picks up a group after its newly
registered active employer sources have completed a crawl or received a
Workday feed read, and its queued exact postings have been checked. Two distinct
employers with newly indexed open postings matching the role, residence and work
arrangement signal enough breadth to try 100 results if the remaining budget
covers it. Otherwise, if its fixed cost fits, Exa Agent takes the
public brief, returned URLs and their known-open, known-closed or unresolved
states, and asks for additional employer requisitions. This feedback prioritizes
searches. The index and matching workflow still verify the posting and apply the
workspace's full criteria.

The wider Search and low-effort Agent each provide one follow-up per initial
receipt. New searches for the group wait while that cycle is pending, up to a
week. Paid calls share `SOURCE_DISCOVERY_DAILY_USD`; an Agent submission saves
its run ID so status reads and retries use the same run. Returned URLs and known
requisition aliases from the initial search are dropped before validating the
follow-up. A cycle with zero verified employers across both passes waits out
its seven-day window before the group can start another query. Later plans
receive the verified employer counts for each group. Company and demand
candidates go through the harvest validator. It
checks linked job pages before searching linked employer sites for sitemaps.
Paid responses are saved before batch validation, and source attribution is saved
with registration. Ashby requisitions can be queued even if their board is
already registered. The board crawl checks a bounded set of exact employer
pages missing from the listing and closes them only on explicit removal.
Transient validation retries reuse saved leads.

**Benchmark.** Run `source_discovery` with a frozen registry, rejections, audit
misses and held-out references. The same evaluator runs employer lookups alone
and employer lookups plus demand discovery at each budget. Set `search_briefs`
to a mapping of case labels to representative saved criteria and `public_titles`
to role titles drawn independently from the pre-run public index. For each
independently reviewed eligible reference, set
`matching_briefs` to the labels it would serve. The benchmark runs normal
discovery, a normal crawl, and any eligible follow-ups and their new sources
in a disposable database, then scores unique
openings found for those briefs per dollar and how many briefs benefit. It
also reports sources, coverage by sample, and all-in cost. Keep the briefs and
references fixed for the live comparison.

**Parameters to tune first.** Verified openings per dollar at each search
depth, and the number of distinct yielding employers that warrants widening.

### 5.13 Site publisher

**Contract.** A site's host and a sample of its postings go in. Employer, staffing agency, job board or unclear comes out, with the reason. Only job board makes the site an aggregator. An employer or agency taken for a job board is the primary error, since its openings leave the index. A job board missed is the secondary error.

**Structure.** One Luna read when a site is registered, after the free check in 3.1, counted under the `site_publisher` daily budget inside the background share. An unusable answer is unclear, and the site keeps its postings. A failed call leaves the site unregistered for a later harvest, and a spent ceiling stops the harvest, which resumes where it stopped. Each verdict and reason is logged as `site_publisher_read`.

**Benchmark.** Target `site_publisher`, on a synthetic panel of boards that hide the employers behind one name, each kind with twins that must stay: groups and franchises, employers with unrelated roles, and agencies that withhold their clients.

**Parameters to tune first.** `PUBLISHER_DESCRIPTION_CHARS` and `jsonld.EMPLOYER_SAMPLE`.

## 6. Tooling

Each tool is assigned the job it does better than hand-written code.

| Need | Tool | Decision |
|---|---|---|
| Typed generative calls | LangChain chat models with Pydantic structured output | Keep. One invocation path that reserves budget, records usage, and names the step. |
| Conditional workflow | LangGraph | Keep for screening, where the graph is the funnel: fact nodes, one `check` node, and routing on what `check` still needs. |
| Narrow decisions over supplied evidence | Jev through Vercel AI Gateway | Evaluated for title triage, application form requirements, and description location facts. On the 516-case decisions set Jev kept the same 76 of 95 good openings as Luna on the form stage, removed 21 fewer dismissed openings, and cost 2.92 times as much per form. |
| Facts from structured sources | Board adapters, schema.org `JobPosting` markup, and application form readers | Keep and extend. A fact a source publishes as a field is never read by a model. |
| Jev client | `langchain-typesafe` `TypeSafeClassifier` | Candidate replacement for the hand-written request and response parsing. It must keep per-attempt usage and the 402 billing response visible to Rolewatch's accounting. [LangChain integration](https://docs.langchain.com/oss/python/integrations/providers/typesafe) |
| Source discovery and first-party retrieval | Exa Search | Keep. |
| Typed answers about one employer or opening | Exa Decisions | Tried for employer headquarters and dropped. On 60 decisions-set cases it resolved 7 headquarters alone, changed no outcome, and cut cost per resolved question by 1.2%. Production keeps the follow-up read. |
| Benchmark execution, recording, and replay | `rolewatch.evals` | Build. The case loop and the recorder are small and sit at functions that already exist. An HTTP cassette library would add a dependency and a request-matching problem across two HTTP clients. |
| Experiment comparison in a hosted UI | LangSmith | Adopt for synthetic panels once uploading them is approved. Traces contain model inputs, so private sets never upload. [Observability](OBSERVABILITY.md) |
| Step contracts | Pydantic models at every provider boundary | Keep. |

Jev's own guidance matches the failures recorded so far closely enough to serve as design rules. [How to build with TypeSafe](https://docs.typesafe.ai/concepts/how-to-build-with-system-one) · [Model limitations](https://docs.typesafe.ai/model-jaggedness)

- **Ask atomic questions and combine them in code.** One question per property, with explicit options that include unclear.
- **Send only the state a question needs.** Accuracy falls as unrelated state grows, so passage selection is a parameter of its own.
- **Keep arithmetic and comparisons in code.** Jev is unreliable at numbers, dates, and time zones. It selects the stated range, and code decides whether the residence falls inside it.
- **Read literally.** A careers-page label, travel, and citizenship each need their own criterion text.
- **Set thresholds by the cost of the action.** Excluding a job needs a higher probability than forwarding a title.
- **Check option order.** Choice answers can lean toward the first option, so the benchmark reverses the order on a sample.

Two additions are left out on purpose. A separate benchmark service would add a second place for semantics to drift. Automated prompt optimization needs a locked holdout per step before it can be trusted.

## 7. Benchmark process

The loop is one target, one change, one scorecard. Changing the title model runs only title triage and shows which titles newly pass or drop, what the extra forwards cost downstream, and how latency and spend moved. Changing a screening route also runs the composed target.

### 7.1 What a target is

A target has four parts: the function production calls for that step, a dataset of frozen inputs with a reference for that step's question, a scorer, and the step's named parameters. Each target is one module under `server/rolewatch/evals/targets/`, loaded by name, so adding a target edits no shared file.

### 7.2 One runner

```sh
python -m rolewatch.evals <target> --dataset <path> [--baseline report.json] \
    [--set module.CONSTANT=value ...] [--record DIR | --replay DIR | --cache DIR] \
    [--max-usd 2] [--repeat 3] [--out report.json] [--markdown summary.md]
```

`--set` overrides a named parameter for the candidate arm and is recorded in the report next to the revision. A parameter is named by the module that reads it. For the search-suggestions judge, use `evals.jev.MODEL` and `evals.jev.TIMEOUT`. The CLI also accepts their earlier `jev.MODEL` and `jev.TIMEOUT` names in commands and saved recordings. `--max-usd` is a hard cap: each live call reserves its worst-case cost before it is sent, and a call that would exceed the cap is refused. `--baseline` pairs the run with an earlier report on identical input digests and lists every changed case.

### 7.3 Three ways to run

| Mode | What runs | What it proves | Cost |
|---|---|---|---|
| `--replay` | Saved provider replies through the real validators, policy, and route. A request with no saved reply fails the case. | A refactor changed nothing. A cutoff sweep over saved Jev probabilities. | Free |
| `--cache` | Saved replies where the request is identical, live calls where it is new | A paired comparison in which shared requests get identical replies, so only the change under test can move a result | New calls only |
| Live | The production route with live tools and retries | The complete user outcome on a capped fresh sample | Full |

Replies are saved by step and request digest, and the request is never stored. The digest covers everything that determines the reply, including the full output schema and the model options.

Use a separate directory for `--record` and a shared reply cache. A cache run can reuse replies from a per-case recording while keeping the original recording format. A recording directory admits one writer at a time.

Recordings, reports and committed evaluation datasets are written by one function, `dump_json` in `evals/recordings.py`: compact JSON, with reports and datasets putting each top-level key and list item on its own line so diffs stay readable. Do not pretty-print them.

To replay a shared cache with the same providers and overrides, save the run's report as `report.json` in the cache directory or pass the report with `--baseline`.

A scorecard's cost and latency count every call at the cost and latency saved with its reply, including calls served from a recording. An arm that runs second on a shared cache therefore does not look cheaper. What a run actually spent is reported separately. Recordings for synthetic panels are committed, so every pull request replays real replies through the real route without keys. Recordings built from workspace data stay under the ignored `data/evals/` directory. A prompt change misses the recording and forces a paid run from trusted code, which is the intended gate.

### 7.4 Datasets and references

Public panels are synthetic cases in versioned JSON under `server/tests/fixtures/`, one file per target, safe for CI. Private sets are built on demand from the workspace database into `data/evals/` and never leave the machine.

Every case records the stage input, the brief and profile revision at decision time, the source snapshot, a group key for the employer and requisition family, and the split. Replaying historical inputs answers whether the code would have done better then. Replaying the current brief answers whether the job fits now. These are different datasets.

References are specific to a stage:

| Stage | Reference | Never substituted by |
|---|---|---|
| Title triage | Whether the title and saved brief warrant a read, including ambiguous titles | A later posting verdict or application decision |
| Matching | Open openings the workspace applied to, restored, saved, or hand-labeled | A visible opening nobody dismissed |
| Fact stages | The facts the posting states, with accepted quotes | A screening outcome |
| Screening | Visible or excluded, the deciding criterion, and the accepted claims | Agreement between two engines |
| Recommendation and questions | Whether the evidence supports the rank, and whether a question was warranted | An application |

User decisions are weak labels that locate cases. An application suggests the opening should have been visible, a skip with a reason points at a criterion, and a restore marks a false drop.

The owner's own decisions are the exception: they are the screening gate set. Applied and restored openings must stay visible. Declined openings, grouped by the reason the owner gave, must be screened out, except the ones the rules keep visible with a flag: a declined opening is flagged when its reason is a missing skill, or when the screening saved at the time could not place its location behind a country or remote reason. Only a clear conflict is a reason to hide. A flagged opening declined for a country or remote reason is also handled right when a location rule (residence, work arrangements, authorization, employer locations or local payroll) hides it, since the posting now states the conflict the owner saw. A flagged opening hidden by any other saved setting, such as work the brief avoids or an excluded posting language, is handled right too: a setting that says hide is followed. From `server/`, build or refresh it with `python -m rolewatch.evals.decision_set --out ../data/evals/screening-decisions --workspace <id>`, which reads production through `ops/prod-sql.sh`. A refresh follows the decisions as they stand: it adds new ones, updates labels, and drops withdrawn ones. A frozen case keeps its posting and its application form (a form that failed to load is read again), so both sides of a comparison read the same inputs, and a decision that stands keeps its label even when the screening behind a location flag has since changed. A job with no saved text, such as a tracker import, takes its text from the job index when the opening is still there. A decision with no text anywhere is counted, not frozen. An applied opening that breaks the owner's own settings is not a good opening: add `--drop <job id>` to leave it out of the set, and every later refresh keeps it out. Keep the set on the always-on Mac and refresh it weekly. Run it with `python -m rolewatch.evals screening --dataset ../data/evals/screening-decisions --max-usd <cap> --out ../data/evals/<report>.json --markdown ../data/evals/<report>.md` (24 cases at a time; `--workers` changes it). While iterating, add `--sample 150` to both runs for a fixed subset that keeps each label's share; run the full set on the final head. Both runs of a comparison must use the same copy of the set: the report saves its `source_digest`, and a comparison against a baseline from another copy stops with an error. The report leads with "Good kept X of N · bad removed Y of M", then "Flagged correctly Z of K" with the flagged openings that were shown without a flag, hidden, or not run, and breaks the removals down by reason. The same run is the ranking bench. Over the decided openings it keeps visible, it reports how often an applied or restored opening ranks above a declined one (0.5 is chance), the same against the hard negatives (declined openings screening still rated strong or plausible, the ones that looked like a match), and how many good openings land in the top 10 and top 25. No step learns from these decisions, so the set stays a holdout for ranking too. A flagged opening is a visible result that asks the user something: `needs_review`, an unknown, or a requirements gap.

For the full gate, use every confirmed application with a saved description. The builder reports how many applications it could freeze and how many lacked text. Employer rejections and closed applications remain positive examples. Restores and unknown stages do not count toward application coverage. The report counts unique applications and employers, then shows how many passed the location filter and how many also passed screening on every repeat. The ranking cutoff is measured separately. Check the individual regressions even when the totals match.

For screening, draw first-assessment events uniformly from the frozen traffic window. Use the full draw for cost, latency, and early-exit frequency. Take a separate employer-balanced subset for finding quality regressions. Preserve membership and report both denominators.

On the quality subset, a paired run emits every disagreement between baseline and candidate plus a random tenth of the agreements, since failures that both arms share never appear as disagreements. Only those cases are adjudicated. Errors a candidate introduces or fixes are counted among the disagreements, and their rate is taken over comparable cases in that subset. The reviewed agreements estimate the errors both arms share, weighted by the sampling rate. Adjudicated cases join the development set.

Splits are made by group, so reposts, duplicate ads, and near-identical employer templates stay together. Cases that have been tuned against are regression cases. Rare, costly failures live in a challenge set that is reported separately.

### 7.5 Scorecard

| Block | Fields |
|---|---|
| Header | Target, revision, dataset and version, split, mode, route, model per step, parameter overrides, step digests, pricing date, budget |
| Coverage | Attempted, completed, comparable, total. Statuses for missing baseline, changed input, exhausted cap, outage, invalid reply, and missing recording. |
| Quality | Primary and secondary error counts with denominators. Changed case IDs with the reason. Unsupported exclusions, citation correctness, unknowns preserved. |
| Cost | Dollars per provider and per step, per item, and per 1,000 items, including failed attempts, follow-ups, and calls served from a recording. Billed and estimated amounts are marked. Evaluation spend is a separate line. |
| Downstream | Items forwarded to the next stage, the cost those items incur there, and the final outcomes |
| Latency | p50 and p95 per item and per step, split by path |

Three cost denominators answer three decisions. For a prefilter, cost per incoming posting is the gate's cost plus the forwarded fraction times the average completion cost of the forwarded items. For title triage, the extra detail fetches and assessments are charged to the triage experiment. For source discovery, the measure is incremental cost per additional opening the index holds.

### 7.6 Impact gate

No change to an AI step merges without its measured impact in the pull request. Changes fall into two classes.

| Class | What it is | Required evidence |
|---|---|---|
| Neutral | A refactor, tooling, or documentation. No step digest changes. | Step digests unchanged, and `--replay` of the committed recordings reports zero changed cases. |
| Behavior-changing | Any change to a prompt, schema, model, named parameter, route, or policy | A paired scorecard against `main` for every affected target, on the same cases with a shared cache. A default change also needs the fresh sample for that step. |

A behavior-changing candidate is judged in this order:

1. **Quality decides first.** The primary error is the one that hides something the user should have seen: a protected title dropped, an original posting missed, a verified opening wrongly excluded, or fewer eligible openings found. The secondary error is noise passed forward. A candidate is rejected when any challenge case newly fails, when primary errors rise by more than one per 100 cases, or when secondary errors rise by more than three per 100. The allowance is never less than one case.
2. **Cost decides among candidates that pass.** With quality equal or better, the candidate passes the cost check when all-in cost per item rises by no more than 10%. A larger rise needs a stated quality gain and the owner's approval. With quality worse but inside the tolerance, the candidate passes the cost check only when all-in cost falls by at least 30%.
3. **Bound latency and require a gain before promotion.** Before opening the holdout, record the owner-approved material gain (metric and minimum improvement) and maximum p95 for the target. For screening, the p95 ceilings are 110% of the Luna baseline overall and on the same postings both routes retain. Qualifying gains are one fewer false drop per 100 quality cases, 10% lower all-in cost per traffic event, or 10% lower overall p95. Measure cost and live latency on representative traffic at matching concurrency. An existing stricter deadline still applies. Passing every ceiling with no material gain keeps the baseline. Missing measurements give an inconclusive result.
4. **Preserve screening features.** Compare Recommended eligibility and warranted profile questions case by case, even when visibility agrees. A newly lost evidence-supported recommendation or warranted question blocks promotion. Review semantic differences against the posting and profile. Equivalent wording passes.

A screening change needs one more number. Run the decision set on `main` and on the candidate, and put "good kept X of N, bad removed Y of M, flagged correctly Z of K" for both in the pull request. The set is the main quality gate for screening. The 24 reviewed postings stay as a regression check and never decide a change alone. The paired decision check rejects each newly lost good opening, including at the location filter before ranking, each newly admitted declined opening and each newly mishandled flag. A gain on a different posting cannot offset a regression. Review each loss with the owner before promotion. No screening change merges without these numbers.

A fix for a failure seen in production starts with the case. Add a synthetic rewrite of the failing posting to the step's challenge set, with a twin that must stay visible, and show the scorecard failing on it before the fix and passing after. A fix whose scorecard shows no changed case has not been measured.

Small samples certify little. With zero failures in *n* independent cases, the 95% upper bound on the failure rate is about 3 divided by *n*: sixty clean cases allow 5%, and one hundred fifty allow 2%. Cases from one employer are correlated, so the count that matters is the number of groups. Changed and borderline decisions are repeated to separate model variance from a real change. A paid run that fails on budget or outage is inconclusive and never counts as a pass. A case whose decision differs across three runs of the same input fails, whatever its majority answer. The three runs never share a cache, so each gets independent replies.

### 7.7 Place in the development cycle

| When | What runs | Result |
|---|---|---|
| Every pull request | The step digest test, `--replay` of the committed recordings, and the existing worker, API, and browser tests | Required check. No paid keys on pull request code. |
| A prompt, model, parameter, route, or policy changes | A budget-capped paired run of each affected target from trusted code | Scorecard summary in the pull request, judged by the impact gate |
| Before a default changes | The fresh sample with `--cache`, adjudication of the disagreements, then a capped live sample | Promote the named step or keep the baseline, with a one-step rollback recorded |
| After a default changes | A new sample from later traffic | The result is confirmed or the default is switched back. The previous engine stays selectable until the owner retires it. |

The [model regression workflow](../.github/workflows/model-regression.yml) is the trusted runner. Evaluation keys are separate from production keys and have their own spending caps, so a benchmark cannot exhaust production credit.
