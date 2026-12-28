# Kelvin inbox review

**24 emails became 21 cases. Eight had enough information for a draft.** The team can check the evidence, edit a reply or redirect a case. I’d keep sending off while the team compares its replies with the AI’s. The 7 a.m. export can tell an agent when a visit was booked, but it can’t tell a customer where the technician is now.

[Client note](CLIENT-NOTE.md) · [Results for all 24 emails](output/queue.json) · [35-second walkthrough](output/walkthrough.webm) · [Original sample](data/client-inbox.json)

## Run it

Use Python 3.10 or newer. No packages to install. Run this from the repository root to open the saved review offline.

```sh
python app.py --demo
```

Visit [127.0.0.1:4173](http://127.0.0.1:4173). **Saved run** means the app is displaying the included results. No model call or mailbox connection is made. Press Ctrl+C to stop.

| Command | What it does |
| --- | --- |
| `python app.py` | Process the sample with the model and open the new queue. |
| `python app.py --build` | Process the sample and write JSON without starting the dashboard. |
| `python -m unittest discover -v` | Run the tests offline, including message coverage, ticket mismatches and unsafe drafts. |

Fresh runs use **GPT-6 Luna** via the OpenAI Responses API when `OPENAI_API_KEY` is set, otherwise through a signed-in Codex CLI on your PATH. I used Codex for the included run. Model answers can vary. Fresh results go to `output/local/queue.json`, separate from the saved demo. Use `--input other.json` for another fictional inbox in the same format.

## Check the decisions

| Outcome | Cases | What to look for |
| --- | ---: | --- |
| Escalate | 4 | The microwave incident comes first without a ticket number. The warranty email has its identity number masked. |
| Manual review | 7 | Search for SR-40112. Dispatch sees three messages together. The booking alone can’t establish an arrival time. |
| Draft | 8 | Search for SR-40099. Two messages share one draft. Compare its date and time with the booking. |
| Other | 2 | The supplier invoice goes to accounts payable. The sales pitch gets no customer reply. |

Try **Edit routing** or **Edit draft**, then **Save review**. **Mark reviewed** accepts a suggestion unchanged. Corrections stay in this browser for the same report. **Export reviews** downloads the suggestions and corrections together. No browser action sends mail.

## How it works

1. [Python matches complete ticket references](src/tickets.py) and [groups the messages](src/triage.py) in time order. A partial reference like `SR-4011` is never completed by guessing. Each email appears once in `cases[].messages`. The `reviewWith` field points to the case that covers it.
2. [Luna](src/model.py) sees masked text, lookup results, service status and relative visit timing. The [prompt](src/review-prompt.txt) asks it to choose the route, priority and owner, explain the decision and write in the customer’s language.
3. Python checks the [response structure](src/review.schema.json) and matches answers by case key. It inserts the actual booking details into drafts. Missing or repeated keys stop the run. Missing facts or invented digits withhold the draft. A reviewer still needs to check the meaning.

I checked all six scheduled drafts against their dates and windows. The other two drafts described a pending part or technician assignment without promising a date. The sample has no sender addresses, so agents must verify that grouped messages belong together.

**Use fictional data for evaluation.** The app masks the sample’s identity number, phone number and references before inference. Masking can miss personal data. The sample is processed in batches of up to 25 cases. Mailbox mode processes one conversation at a time.

## What I’d change next

For a few days, I’d have agents handle incoming mail independently before seeing the AI’s suggestions. Each day we’d compare routing, factual accuracy and missed escalations, review disagreements and test corrections on fresh cases. I’d target next Monday for automatic replies to verified future appointment questions only if the model matches the team’s accuracy with no missed critical escalations or incorrect disclosures. If the evidence is too limited, review continues.

At 1,800 emails a week, two minutes per email adds up to **20 hours per person per week** for the three agents. They’d need a shared queue, restricted access, retention limits and a way to acknowledge urgent cases.

Assuming 1,000 input and 250 output tokens per email at [Luna’s standard rates](https://developers.openai.com/api/docs/models/gpt-6-luna), inference would cost about **$0.41 per week**. I’d budget another $40 per month for hosting, storage and monitoring. These are estimates. Staff time, integration and existing licenses are separate.

## Optional connector prototype

The sample has no sender addresses. I tested delivery with fictional addresses and a simulated booking service. The prototype has not been connected to Kelvin’s systems. The checked-in settings select local review and disable live sending.

<details>
<summary>Run the sandbox or inspect the proposed ticket API and live settings</summary>

Change `mode` in [config/kelvin.json](config/kelvin.json), or override it for one run with `--mode`. Run `python app.py` in any mode. The dashboard runs on loopback.

| Mode | Inbox | Tickets | Delivery |
| --- | --- | --- | --- |
| `local` | Supplied JSON | Export in the same JSON | Review only |
| `sandbox` | Fictional `.eml` messages | Local HTTP service | Threaded `.eml` files in a local outbox |
| `live` | Unread, unanswered IMAP messages | Read-only HTTPS API | Preview by default. SMTP requires `live.autoReply: true`. |

### Try the connectors

```sh
python app.py --mode sandbox --once
```

This starts a [temporary HTTP service](src/sandbox.py) on loopback and generates two messages about the same future booking. It uses the configured model and simulates sender authentication. In my run the registered address got a reply in the local outbox. The other request went to review without booking details. The terminal prints the mailbox and report paths. The sandbox never contacts SMTP. Masked message text still goes to the model.

Omit `--once` to open the dashboard and poll every `mailbox.pollSeconds` seconds. For your own fixtures set `mailbox.sandboxTicketApiUrl` to a service such as `http://127.0.0.1:8080/v1/tickets` and put fictional messages with From, Date and Message-ID headers in `<mailbox.sandboxDir>/inbox/`. Leave the URL null for the built-in example.

### Proposed ticket API

The [ticket connector](src/ticket_api.py) reads one ticket by exact reference. For example, `GET /v1/tickets/SR-12345` returns HTTP 200 with `application/json`. Only the reference goes to the service. The path and fields are placeholders until Kelvin confirms its API.

```json
{
  "ticket": "SR-12345",
  "status": "scheduled",
  "product": "Freezer",
  "visit_date": "2026-12-13",
  "slot": "10:00-13:00",
  "verified_email": "customer@example.invalid",
  "as_of": "2026-12-11T07:00:00+05:30"
}
```

`as_of` is when the service checked the record, with a UTC offset. The example dates illustrate the format. Return current readings, use null dates and slots for unscheduled visits, and return a null `verified_email` if the customer has no independently verified address. Only `product` is optional. A 404 means no record. Timeouts, invalid responses, stale readings and mismatched owners also withhold the booking and block delivery. There is no file fallback.

### Live setup

1. Copy [the config](config/kelvin.json) to the ignored path `private/kelvin.json`. Set `mode` to `live`. Replace `live.ticketApiUrl` with the HTTPS base URL ending at the tickets collection. Configure `live.imapHost`, `smtpHost`, `folder` and `authServer` for a dedicated test mailbox. The app rejects the example endpoints.
2. Supply `TICKET_API_TOKEN` (read-only bearer token), `MAIL_USER` and `MAIL_PASSWORD` through the environment. Use `MAIL_FROM` if the sending address differs from the login. The mailbox must support password or app-password access, IMAP over TLS and SMTP over TLS on 465 or STARTTLS on 587. Never commit credentials.
3. Run `python app.py --config private/kelvin.json --once` with `autoReply` off first. The terminal prints the queue location. Omit `--once` for polling and the dashboard. Previously previewed messages stay unsent when delivery is enabled.

**Automatic delivery** requires a normal-priority model draft, a future appointment, an exact registered address match and a trusted receiving server’s matching DMARC pass. Messages and service readings must be from today and recent (60 minutes by default). Immediately before replying, the worker checks the booking and owner again, then checks that the same conversation is still unread and unanswered. Attachments, automated mail and follow-ups to a previously handled thread require review. For broken MIME or mail larger than 256 KiB including attachments, open the original in the mailbox.

The receiving server must strip forged [Authentication-Results headers](https://www.rfc-editor.org/rfc/rfc8601.html#section-5) and put its own result first. DMARC authenticates the domain. It cannot prove who controls an individual account. Keep sending disabled unless the mailbox administrator confirms this setup and the team has validated the pilot.

The [delivery journal](src/journal.py) under `output/local/` records each claim before SMTP. A timeout or interrupted send stays flagged for reconciliation. Check the mailbox before manually replying. Keep the journal across restarts. It contains review data and prevents replay. Browser edits never send or retry mail.

[The worker](src/worker.py) uses separate [mail](src/imap_smtp.py) and [ticket](src/ticket_api.py) connectors. Both the worker and the sample run use the same model and draft checks. The ticket lookup, mailbox check and SMTP send are separate operations, so a change can still arrive between them. I’d verify the provider’s support for reserving a conversation before enabling delivery.

</details>
