# Kelvin inbox review

Kelvin wants automatic replies by Monday. I’d start with a queue that shows the original messages, the matching ticket and a suggested next step. **24 emails became 21 cases and 8 draft replies.** A person decides what to send. The app cannot send mail or change a booking.

[Client note](CLIENT-NOTE.md) · [All 24 results](output/queue.json) · [35-second walkthrough](output/walkthrough.webm) · [Original sample](data/client-inbox.json)

## Try the saved review

Run this from the repository root with Python 3.10 or newer. No install, API key or network access is needed for the demo.

```sh
python app.py --demo
```

Open [localhost on port 4173](http://127.0.0.1:4173). The **Saved run** label means you’re viewing the included model output. Press Ctrl+C in the terminal to stop the server.

| Outcome | Cases | What to check |
| --- | ---: | --- |
| Escalate | 4 | The microwave incident comes first, even without a ticket number. |
| Manual review | 7 | Search for SR-40112. Dispatch sees all three emails together. The morning export can’t give a live ETA. |
| Draft | 8 | Search for SR-40099. Two emails share one draft. Compare its date and time with the booking. |
| Other | 2 | The overdue supplier invoice goes to accounts payable. |

Try **Edit routing** or **Edit draft**, then **Save review**. **Mark reviewed** accepts a suggestion unchanged. Corrections stay in this browser for the same report. **Export reviews** downloads the original suggestions alongside the corrections. Export before rerunning.

## Process the inbox again

```sh
python app.py
```

A fresh run uses **GPT-6 Luna** through the OpenAI Responses API if `OPENAI_API_KEY` is set, or a signed-in Codex CLI on your PATH otherwise. I used Codex for the included run. Model answers can vary. A successful run replaces `output/queue.json` and serves the new queue. A failed request exits with an error.

- `python app.py --build` generates JSON only.
- `python app.py --input other.json` processes another fictional inbox in the same format and saves to `output/local/queue.json`. Use `--config` to change [client settings](config/kelvin.json).
- `python -m unittest discover -v` runs the tests offline. They check the saved report against the input, as well as masking, mismatched results, duplicate records, missing references and unsupported drafts.

## How the decisions work

1. Python [looks up exact ticket references](src/tickets.py) and [groups related mail](src/triage.py) in time order. Only a unique match can link messages. Missing or duplicated ticket records stay separate. Each input ID appears once in `cases[].messages`, with its disposition and `reviewWith` ID.
2. [Luna](src/model.py) reads masked subjects and bodies, lookup results, service status and relative visit timing. It [chooses priority, route and owner](src/review-prompt.txt), explains its decision and writes the draft in the customer’s language when appropriate.
3. Python matches the returned case keys and fills in booking facts from the export. It withholds unsupported drafts, including those with invented numbers or missing fields. It can’t verify every sentence. I checked all six scheduled drafts against the exported dates and slots. Neither pending case claimed a visit date.

**Use fictional data only.** The sample’s contact numbers, identity number and references are masked before inference. Masking can miss personal data, and this pilot batches unrelated cases in one model request. The full ticket export stays local.

### Where to start in the code

[app.py](app.py) handles files and the local server. Follow `load_report()` into [`triage()`](src/triage.py) to see the review pipeline. Its `ReviewProvider` interface lets the [offline tests](tests/test_triage.py) exercise the same checks as the live model.

Each request contains up to 25 cases. [The response schema](src/review.schema.json) defines the fields. `validate_reviews()` matches answers by case key, so a reordered response is safe. A missing or repeated key stops the run before saving. When only a draft fails a booking check, `assemble()` keeps the case for manual review and records why. The [browser](web/app.js) keeps human edits separate from the original suggestions.

## What I’d change first

Verify senders and use real thread IDs before grouping mail or disclosing a booking. A shared ticket number alone cannot prove ownership. Then fetch current service records and isolate conversations in separate model requests.

At 1,800 emails a week, two minutes of review per email would take **20 hours per agent per week** across three agents. I’d add a shared queue with restricted access, duplicate detection, retries and acknowledgement of urgent cases. During the pilot I’d measure handling time, corrections, missed escalations and incorrect disclosures.

For a rough API budget, assume 1,000 input and 250 output tokens per email. At [Luna’s standard rates](https://developers.openai.com/api/docs/models/gpt-6-luna) of $0.10 and $0.50 per million tokens respectively, that’s **about $0.41/week** for inference. I’d allow another $40/month for hosting, storage and monitoring. These estimates exclude staff time, integration work and existing licenses.
