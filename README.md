# Kelvin inbox review

A local review queue for the three people handling support at Kelvin Home Appliances. It reads a day of email and a field-service export, flags cases needing attention and prepares a single reply draft for each eligible case. The queue runs offline. There is no send button or mailbox connection.

[Client note](CLIENT-NOTE.md) · [35-second screen recording](output/walkthrough.webm) · [Results for all 24 messages](output/queue.json) · [Fictional input](data/client-inbox.json)

## Run

From the repository root with Node.js 20+ and npm, run

```sh
npm start
```

Open [the review queue](http://127.0.0.1:4173). The command regenerates `output/queue.json`, prints the case list and serves the interface on loopback. No install, API key or network access needed. Stop with Ctrl+C. Use `npm run build` for JSON only and `npm test` for the tests.

## What to try

1. Start with the microwave incident. Even without a ticket, it goes first. Open **Warranty claim documents** to see the masked identity number.
2. Search **SR-40112**. Three messages share one dispatch check. The 07:00 export shows a slot, but no live ETA. Clear the search.
3. Under **Drafts**, open **Status of my service request**. Compare the draft to the ticket, edit it or change its route, and save. Marking a review records a decision locally. It never contacts a customer or alerts an internal team.
4. Filter by review status beside the search box. **Export reviews** downloads the original cases with a separate `review` field for each decision. **Reopen** clears a saved decision. Reviews belong to this browser and this exact report, so export them before changing data. Unsaved form edits are lost on navigation.

## What came back

The 11 December 2026 sample contains 24 messages and 13 tickets. Two tickets marked closed appear in the “open” export. Five messages share two references, giving 21 proposed cases. All times are IST. Dates are interpreted at message receipt so the historical sample replays consistently.

| Queue | Cases | Message IDs |
| --- | ---: | --- |
| Escalate | 4 | m11 (safety), m03 (repeat failure), m08 (identity document), m20 (conduct) |
| Manual review | 7 | m01 + m07 + m15, m02, m13, m14, m18, m21, m23 |
| Draft | 8 | m04, m05, m09, m10, m12 + m22, m17, m19, m24 |
| Other | 2 | m06 (supplier), m16 (sales) |

In the JSON, each message has an initial route, a disposition and a `reviewWith` ID. A linked message points to the latest message in its group. Its original text remains available with sample phone and ID numbers masked. The enclosing case holds the reason, proposed owner, next step, matched ticket and optional draft. The raw input contains the original invented numbers.

## Why these checks

- [Policy](src/policy.js) checks risk and intent before looking for a routine reply. It accepts case and spacing variants like `sr 40133` and never completes `SR-4011` by guessing. A missing, duplicate, stale or incomplete record cannot produce a draft.
- [Triage](src/triage.js) orders messages, groups complete references and keeps the most cautious route. A later status question cannot erase a cancellation or incident. Matching a ticket suggests a link only. The sample has no sender or thread IDs.
- A small vocabulary limits drafts to familiar status requests. Templates quote the snapshot time and an absolute visit window, or state that assignment or a part is pending. Hinglish cues select a Roman Hindi template. No refund ledger, attachments or cancellation API were supplied.
- [Tests](test/triage.test.js) cover the full sample and variations including a hazard with a valid ticket, changed message order, ambiguous references, bad slots and mixed requests. These checks measure behavior on known examples. Keyword rules can miss hazards and the masking patterns do not cover every form of personal data. Use fictional data only.

## Optional experiment with GPT-6 Luna

Would a model make these replies more useful? I tried [GPT-6 Luna](https://developers.openai.com/api/docs/models/gpt-6-luna) through Codex on the eight routine cases. [See all eight previews](output/luna-trial.json). Six stayed the same. Luna picked an apology for the wait in m04 and acknowledged the need to plan leave in m12/m22. Those two cues are also easy to detect locally, so I kept the model out of the default workflow.

The [experiment](src/luna.js) sends only the nine eligible subject/body pairs in one request, with ticket numbers replaced by `[ticket]`. It excludes the other 15 messages and every ticket record. Luna selects one label per case. Local code supplies the wording and ticket facts. A `review` label withholds the preview. This is a test on fictional data, and masking alone is insufficient for a real inbox.

To repeat via the OpenAI Responses API, run `npm run luna` in an environment with `OPENAI_API_KEY`. For a [Codex Cloud network secret](https://learn.chatgpt.com/docs/environments/cloud-environments), the environment must request that key and allow `api.openai.com`. Use Node 24.14+ for the [HTTPS proxy](https://nodejs.org/api/http.html#httpsetglobalproxyfromenvproxyenv). The command writes previews and reported token counts to the ignored file `output/luna-live.json` on success. Missing credentials or invalid output stop the trial. Neither path changes the queue.

At [standard short-context rates](https://developers.openai.com/api/docs/pricing), a hypothetical batch of 1,000 input and 100 output tokens would cost $0.00015 ($0.10 and $0.50 per million, respectively). This is a planning estimate. The recorded Codex run used no API key.

## At 1,800 emails a week

For a pilot, read a mailbox in small batches, deduplicate on provider message ID, and fetch only the relevant current ticket after verifying ownership. Keep attachments out. Store decisions in a shared queue with access control, assignment, retries, audit history and a retention limit. Alert the on-call lead independently of the dashboard and track acknowledgement. Recheck ownership, previous replies and the booking immediately before any future send.

- **Volume** averages 45 incoming messages per hour across five eight-hour days. Split evenly, that is 15 per agent per hour. At an illustrative two minutes per message, review alone takes 60 staff-hours a week, or 20 per agent. Measure peak load and actual handling times before promising savings.
- **Cost** for this local run is $0 in model and hosting fees. For planning, assume $15/month for one small worker plus $25/month for shared storage, backups and monitoring. That is about $40/month or half a cent per email at 7,800/month. These are budget assumptions, excluding engineering, existing mailbox and ticket licenses, and staff time. At a loaded hourly rate of R, the above review scenario adds 60 × R per week.
- **Trust** starts with all cases reviewed. Compare corrections, missed escalations, wrong-ticket matches and handling time against normal operations. Do not extrapolate a safe automation rate from this day. Any future automated lane needs an immediate off switch and a queue for failures.

**First change with more time** — replace ticket-only grouping with verified sender and mailbox thread IDs. Two people can quote the same ticket. They should never receive each other’s information.
