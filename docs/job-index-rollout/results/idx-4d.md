# idx-4d location-read benchmark

No candidate met both rollout gates. The closest arm met the cost target with a warm prefix at **\$0.0000895–\$0.0000901 per read on Batch**. Pricing a prefix write on every read puts it at about **\$0.000149**, above the \$0.0001 target. It returned 13–14 missed and 7–8 wrong work options. It failed the quality gate when two of three runs treated office countries as hiring areas on two hybrid postings. Main returned zero unsupported hiring areas. The stop decision keeps the production reader, digest, daily budget, and hold in place. [Rollout plan](../idx-4d-cheaper-location-reads.md)

## Location panel

The standard-rate benchmark calls cost an estimated \$4.86. The 259 cases were rebuilt from production posting versions through the read-only gateway and scored with the `description_facts` target. Every candidate saw the full description. Each repeat made independent model calls. The model inputs for main came from `cd9ddaf2d`. After PR #394 merged, replaying 28 runs at `39fb7e01b` reproduced every scored result. This covered all main, production-shaped, cache-disabled and 1,280-cap runs, the medium-effort cacheable prompt, the low-effort Chat prompt, and the three low-effort Responses schema arms. A work option matches on the mode, hiring area, and residence time-zone range together. The three component columns compare those facts separately as missed/wrong pairs. An unsuccessful reply is reported in the completion count and does not contribute to the scored totals. [Benchmark instructions](../../DEVELOPMENT.md)

The arm closest to passing both gates used GPT-6 Luna through Responses with low reasoning effort, a 1,280-token output cap, an explicit breakpoint at the end of the static instructions, and evidence first in the structured output. The schema put the exact evidence passage first and defined the scope of the work mode, hiring area, and residence time zone in their field descriptions. Follow-up arms explicitly distinguished an employer's actual operating model from an offered policy while tightening the treatment of office locations. Those arms still increased wrong work options.

| Arm and run | Complete / 259 | Labeled options | Missed | Wrong | Mode | Area | Zone | Input | Cached | Written | Output | Reasoning | Standard / read | Batch / read |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Main 1 | 259 | 76 | 15 | 8 | 11/4 | 5/0 | 2/0 | 2066.7 | 1863.9 | 196.0 | 188.8 | – | \$0.00013824 | \$0.00006912 |
| Main 2 | 258 | 75 | 12 | 7 | 8/3 | 5/0 | 1/0 | 2066.7 | 1158.8 | 901.0 | 182.1 | – | \$0.00021595 | \$0.00010798 |
| Main 3 | 258 | 75 | 15 | 7 | 11/3 | 4/0 | 2/0 | 2066.7 | 1055.5 | 1004.4 | 182.4 | – | \$0.00022796 | \$0.00011398 |
| Main, warm repeat 1 | 258 | 75 | 12 | 7 | 8/3 | 5/0 | 1/0 | 2066.7 | 2059.8 | 0.0 | 185.0 | 138.0 | \$0.00011377 | \$0.00005689 |
| Main, warm repeat 2 | 259 | 76 | 12 | 10 | 6/4 | 5/0 | 1/0 | 2066.7 | 2059.8 | 0.0 | 185.0 | 142.1 | \$0.00011379 | \$0.00005689 |
| Main, warm repeat 3 | 259 | 76 | 12 | 5 | 10/3 | 3/0 | 1/0 | 2066.7 | 2059.8 | 0.0 | 186.3 | 144.6 | \$0.00011442 | \$0.00005721 |
| Main Batch request, Standard probe 1 | 258 | 76 | 14 | 8 | 9/3 | 5/0 | 1/0 | 2004.7 | 17.3 | 1977.0 | 200.2 | 159.2 | \$0.00034845 | \$0.00017422 |
| Main Batch request, Standard probe 2 | 259 | 76 | 16 | 8 | 12/4 | 5/0 | 2/0 | 2004.7 | 17.3 | 1977.0 | 207.7 | 165.1 | \$0.00035221 | \$0.00017610 |
| Main Batch request, Standard probe 3 | 259 | 76 | 16 | 5 | 13/2 | 3/0 | 3/0 | 2004.7 | 17.3 | 1977.0 | 206.1 | 164.9 | \$0.00035138 | \$0.00017569 |
| Responses, evidence-first schema 1 | 259 | 76 | 13 | 7 | 10/4 | 2/2 | 1/0 | 2233.7 | 1042.8 | 12.2 | 98.3 | 58.1 | \$0.00017898 | \$0.00008949 |
| Responses, evidence-first schema 2 | 259 | 76 | 14 | 8 | 9/3 | 5/2 | 2/0 | 2233.7 | 1038.7 | 16.3 | 98.6 | 59.3 | \$0.00017962 | \$0.00008981 |
| Responses, evidence-first schema 3 | 259 | 76 | 13 | 8 | 10/5 | 3/0 | 2/0 | 2233.7 | 1038.7 | 16.3 | 99.9 | 60.1 | \$0.00018022 | \$0.00009011 |
| Output cap only 1 | 256 | 74 | 10 | 7 | 7/4 | 4/0 | 1/0 | 2004.7 | 17.3 | 1977.0 | 208.0 | 165.3 | \$0.00035233 | \$0.00017617 |
| Output cap only 2 | 255 | 74 | 13 | 7 | 9/3 | 4/0 | 2/0 | 2004.7 | 17.3 | 1977.0 | 215.4 | 174.5 | \$0.00035603 | \$0.00017802 |
| Cacheable prompt only 1 | 259 | 76 | 17 | 11 | 11/5 | 6/0 | 2/0 | 2425.7 | 1242.2 | 4.8 | 197.5 | 155.5 | \$0.00022963 | \$0.00011482 |
| Cacheable prompt only 2 | 259 | 76 | 15 | 11 | 9/5 | 5/0 | 2/0 | 2425.7 | 1242.2 | 4.8 | 177.9 | 138.2 | \$0.00021982 | \$0.00010991 |
| Disable cache writes only 1 | 258 | 75 | 13 | 9 | 8/4 | 5/0 | 3/0 | 2004.7 | 0.0 | 0.0 | 218.3 | 175.2 | \$0.00030960 | \$0.00015480 |
| Disable cache writes only 2 | 259 | 76 | 16 | 8 | 10/2 | 7/0 | 2/0 | 2004.7 | 0.0 | 0.0 | 203.6 | 162.0 | \$0.00030227 | \$0.00015113 |
| Disable cache writes only 3 | 259 | 76 | 16 | 9 | 11/4 | 6/0 | 2/0 | 2004.7 | 0.0 | 0.0 | 200.2 | 157.5 | \$0.00030057 | \$0.00015028 |
| Chat, cached prompt and low effort 1 | 259 | 76 | 17 | 9 | 14/6 | 3/0 | 3/0 | 2243.7 | 1060.9 | 4.1 | 103.4 | 63.8 | \$0.00018068 | \$0.00009034 |
| Chat, cached prompt and low effort 2 | 259 | 76 | 11 | 5 | 11/4 | 2/0 | 1/0 | 2243.7 | 1060.9 | 4.1 | 103.2 | 63.0 | \$0.00018060 | \$0.00009030 |
| Chat, cached prompt and low effort 3 | 259 | 76 | 18 | 8 | 13/3 | 5/0 | 2/0 | 2243.7 | 1060.9 | 4.1 | 102.1 | 63.9 | \$0.00018004 | \$0.00009002 |
| Responses, explicit practice rule 1 | 259 | 76 | 10 | 11 | 7/8 | 2/1 | 0/0 | 2251.7 | 1060.6 | 12.4 | 97.0 | 56.4 | \$0.00017853 | \$0.00008926 |
| Responses, explicit practice rule 2 | 259 | 76 | 10 | 17 | 5/12 | 3/3 | 1/0 | 2251.7 | 1056.4 | 16.6 | 105.4 | 64.5 | \$0.00018321 | \$0.00009161 |
| Responses, explicit practice rule 3 | 259 | 76 | 11 | 15 | 7/10 | 3/2 | 0/0 | 2251.7 | 1064.7 | 8.3 | 103.0 | 61.5 | \$0.00018107 | \$0.00009054 |
| Responses, tighter area rule 1 | 259 | 76 | 17 | 10 | 12/5 | 5/0 | 1/0 | 2268.7 | 1077.4 | 12.6 | 82.7 | 40.8 | \$0.00017158 | \$0.00008579 |
| Responses, tighter area rule 2 | 259 | 76 | 11 | 12 | 6/7 | 4/0 | 1/0 | 2268.7 | 1073.2 | 16.8 | 85.2 | 42.5 | \$0.00017329 | \$0.00008665 |
| Responses, tighter area rule 3 | 259 | 76 | 20 | 15 | 12/7 | 6/1 | 2/0 | 2268.7 | 1081.6 | 8.4 | 82.9 | 39.8 | \$0.00017118 | \$0.00008559 |
| Short prompt, no reasoning 1 | 259 | 76 | 16 | 16 | 10/10 | 3/3 | 2/1 | 1530.8 | 0.0 | 0.0 | 42.4 | 0.0 | \$0.00017427 | \$0.00008713 |
| Short prompt, no reasoning 2 | 259 | 76 | 16 | 17 | 9/10 | 3/3 | 1/2 | 1530.8 | 0.0 | 0.0 | 41.8 | 0.0 | \$0.00017400 | \$0.00008700 |
| Cached evidence prompt, no reasoning 1 | 259 | 76 | 19 | 9 | 15/5 | 2/1 | 0/2 | 2197.8 | 1044.9 | 8.1 | 45.9 | 0.0 | \$0.00014889 | \$0.00007444 |
| Cached evidence prompt, no reasoning 2 | 259 | 76 | 18 | 8 | 14/4 | 3/1 | 0/1 | 2197.8 | 1044.9 | 8.1 | 45.2 | 0.0 | \$0.00014855 | \$0.00007427 |
| GPT-5 nano, minimal 1 | 259 | 76 | 22 | 31 | 11/20 | 9/0 | 4/0 | 1530.8 | 0.0 | 0.0 | 82.7 | 0.0 | \$0.00010963 | \$0.00005481 |
| GPT-5 nano, minimal 2 | 259 | 76 | 25 | 35 | 13/23 | 12/0 | 3/0 | 1530.8 | 651.4 | 0.0 | 84.9 | 0.0 | \$0.00008119 | \$0.00004059 |
| GPT-5 nano, low 1 | 225 | 67 | 16 | 31 | 7/22 | 9/1 | 3/0 | 1530.8 | 6.4 | 0.0 | 567.7 | 516.7 | \$0.00030334 | \$0.00015167 |
| GPT-5 nano, low 2 | 219 | 66 | 8 | 30 | 3/25 | 5/0 | 2/0 | 1530.8 | 72.2 | 0.0 | 571.4 | 523.1 | \$0.00030185 | \$0.00015092 |

Token counts are per reply with reported usage, including capped replies. Uncached input is input less cached. Output other than reasoning is output less reasoning. Costs use all reported usage divided by 259 attempted reads. The Batch column applies 50% of Standard rates to the measured usage. Main scored 12–15 missed and 7–8 wrong in the first three synchronous runs, and 12–16 missed and 5–10 wrong across all nine baseline runs. The warm synchronous runs had whole-prompt cache hits, including the posting. Those hits do not characterize the cost of reading a new posting. The production-shaped Chat Completions request was also sent at Standard rates with run-specific cache keys to measure cold-cache economics. Its serialized response schema differs slightly from the LangChain request. Cold-cache pricing puts the closest arm at about \$0.000149 per read and the production-shaped main probes at about \$0.000174–\$0.000176. The first live production batch averaged \$0.000153. Disabling all writes with the original Chat prompt, effort, and cap cost \$0.000150–\$0.000155 per read. No tested arm established quality parity across three runs. Two-run arms were dropped after clear failures.

The 1,280-token cap by itself cut off three and four replies on the two runs. At 2,048 tokens, one of the three production-shaped Standard probes and two of the first three synchronous main runs each cut off one reply. [OpenAI model pricing](https://developers.openai.com/api/docs/models/gpt-6-luna)

GPT-5 nano is cheaper per token and is deprecated. On minimal effort it incorrectly returned 31–35 work options. Low effort raised both cost and the number of capped replies. The evaluation key received 404 responses for GPT-4.1 nano. [GPT-5 nano pricing and status](https://developers.openai.com/api/docs/models/gpt-5-nano)

## Live Batch cache check

All 36 synthetic Chat Completions reads finished. Each arm used 12 distinct posting suffixes. The breakpoint in the third arm came immediately after the shared system block.

| Chat Completions Batch arm | Cache hits / 12 | Writes / 12 | Avg. input | Avg. cached | Avg. written | Avg. output | Avg. reasoning |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Implicit, short shared prefix | 0 | 12 | 1,675 | 0 | 1,672 | 161.2 | 98.2 |
| Explicit, no breakpoint | 0 | 0 | 1,675 | 0 | 0 | 150.0 | 87.0 |
| Explicit, cacheable system block | 11 | 1 | 2,180 | 1,220.1 | 110.9 | 163.6 | 100.7 |

Every hit read 1,331 cached tokens. The single write stored 1,331 tokens and left the changing suffix at the uncached input rate. Chat Completions Batch honored both settings. This 36-request test does not establish the cache hit rate of a production-sized batch. [OpenAI cache controls](https://developers.openai.com/api/docs/guides/prompt-caching)

A separate 18-request Responses batch finished all reads. Its six implicit requests wrote cache tokens, its six explicit requests without a breakpoint wrote none, and five of six requests with the shared breakpoint hit the cache. All 18 requests reported exactly the input count returned before submission.

## Reservation and reread cost

The production ledger recorded **\$1.9731799375** spent and **\$0** held after the first 12,936-read batch settled on December 9, 2026. That is **\$0.00015253/read** averaged across reads. At that rate, a \$15 budget covers about 98,300 reads before considering throughput and retries. The first batch size implies a mean hold of at most \$0.001160 per read under the \$15 cap. The worker currently prices serialized request bytes and provider framing at the cache-write rate, then adds the output cap.

OpenAI's input-token count endpoint is free and accepts the same input and response schema as Responses. A synthetic Standard request reported 860 input tokens in both the count and inference responses. Chat Completions has no corresponding exact input count endpoint, and the public `tiktoken` model table does not map GPT-6 Luna. The exact count would require using Responses for the read itself. [OpenAI token counting](https://help.openai.com/en/articles/4936856-understanding-and-counting-tokens)

For a qualifying Responses arm, use its counted input at the highest applicable input rate and the output cap at the output rate. With 2,234 counted tokens, the 30-minute cache-write rate, and a 1,280-token cap, the representative Batch hold is about **\$0.000460 per read**. A \$15 budget could hold about **32,600** such requests from an empty ledger. This is a projection for uniform requests. Admission still has to price and reserve each request before submission, and settlement has to release the unused hold.

The December 9 snapshot had **455,483 open postings and 407,987 distinct title/description inputs**. If a new digest made the full snapshot due, it would cost **\$40.80** at the target, or **\$36.51–\$36.76** at the measured rate of the closest arm. The projection includes inputs already waiting for their first read. The first production batch’s observed rate would put the same full-snapshot cost at about \$62.23. This PR records the gate result, so it triggers **\$0** of digest-driven rereads.
