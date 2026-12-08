# 6b. Application facts

| | |
|---|---|
| Pull request title | Starts with `6b - ` |
| Batch | 6, prompted with 6a and 6c |
| Starts after | Batch 5 is merged |
| Class | Neutral. New functions with no caller in screening. |
| Paid runs | Baseline and recording, capped at \$1 |
| Needs the owner | Merge |

## Goal

Read the application form of any posting as structured questions, and turn the questions into requirement facts with one narrow model step that sees nothing but the questions.

## Read first

- `ApplicationRequirement` in `server/rolewatch/posting_facts.py`.
- `server/rolewatch/boards/application.py`: the Ashby, Greenhouse, and Lever readers, `_form_questions`, and how reads are observed under the provider name `ats_form`.
- [Conventions 9 and 10](../AI_WORKFLOWS.md#4-conventions-every-step-follows).

## Build

1. **Structured forms.** `read_form(target) -> Form`. A `Form` has `state` (`read`, `no_reader`, or `read_failed`) and `questions`, each with an ID, label, required flag, and options. Keep the three existing readers on this shape.
2. **More readers.** Add SmartRecruiters and Workday, reading only what an applicant can see without signing in.
3. **Step `application_requirements`.** Input: the questions of one form and nothing else. Output: for each question, a list of requirements, each a `kind` from the `ApplicationRequirement` kinds with a `country` or null. An empty list means none. One question can state several, such as authorization and onsite attendance. One request per form. List the step in `ai_steps` with its own model constant and an engine constant set to `luna`.
   - A question about work authorization, a visa, sponsorship, or citizenship for a country is a requirement whether or not the form marks it required, because asking it shows where the role hires. Record the required flag on the claim.
   - For the other kinds, code keeps a requirement only when the question's options leave no answer that avoids it, or, for a question with no options, when its text states the requirement. Being required to answer does not make the answer a requirement.
   - A country comes from the question or its options. Named visa types identify their country through one small table in code.
4. **`application_facts(form) -> PostingFacts`.** Claims have source `application_form`, the question ID as `ref`, and the question text as `quote`. A form that was not read leaves the fact `unread` with its cause. A failed classification call raises, so the caller retries it. A form read with no such question leaves it `unstated`.
5. **Target `application_facts`.** Cases are the forms in the incident set. Score requirements missed, requirements invented, wrong countries, and agreement across three runs. Record the panel and commit it.
6. **Log event** `application_form_unread` with the host and cause.

## Leave alone

- `application_source` and its callers in `employer.py` and `graph.py`. Block 7 deletes them.
- The posting description. This step never receives it.

## Done when

- A unit test asserts the step's payload contains only question fields.
- The panel replays in CI with zero changed cases, and three runs agree on every case.
- Step digests for existing steps are unchanged.

## Impact evidence

The `application_facts` scorecard with cost per form, and for each board kind whether a reader exists and its read success on the private sample.

## Owner actions

**Before merge**

- Give the agent the OpenAI evaluation key.

**After merge**

- None when the panel was recorded locally. Otherwise run Model regression on `main` with `check=record`, `target=application_facts`, `dataset=tests/fixtures/posting_facts_eval.json`, and commit the artifact as `server/tests/fixtures/recordings/application_facts/`.

**At deploy**

- None. Nothing in screening calls the new functions.

## Stop and report if

- A board's form cannot be read without signing in or solving a challenge. Report it as `no_reader` and do not work around it.
- The same form gives different requirements across runs. Report the question and both answers.
