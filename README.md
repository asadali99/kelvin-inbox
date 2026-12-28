# Kelvin inbox review

Kelvin wants automatic replies by Monday. **24 sample emails became 21 cases and 8 draft replies.** I’d start with supervised review. The Python app can also read an IMAP mailbox and reply over SMTP for a narrow set of verified appointment questions. The sample and saved demo never send mail.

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

The checked-in config selects `local`. Fresh reviews use **GPT-6 Luna** through the OpenAI Responses API if `OPENAI_API_KEY` is set, or a signed-in Codex CLI on your PATH otherwise. I used Codex for the included run. Model answers can vary. A successful local run replaces `output/queue.json` and serves the new queue.

- `python app.py --build` generates JSON only.
- `python app.py --input other.json` processes another fictional inbox in the same format and saves to `output/local/queue.json`. Use `--config` to change [client settings](config/kelvin.json).
- `python -m unittest discover -v` runs the tests offline. They check the saved report against the input, as well as masking, mismatched results, duplicate records, missing references and unsupported drafts.

## Switch the input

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

This starts a [temporary HTTP service](src/sandbox.py) on loopback and generates two messages about the same future booking. It uses the configured model and simulates sender authentication. In my run the registered address got a reply in the local outbox. The other request went to review without booking details. The terminal prints the mailbox and report paths. No mail leaves the machine.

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

## How the decisions work

1. Python [extracts exact references](src/tickets.py). The local sample has no sender addresses, so it groups messages by unique ticket match. The mailbox worker groups by sender and email thread before looking up a booking. Each ID appears once in `cases[].messages`, with its disposition and `reviewWith` ID.
2. [Luna](src/model.py) reads masked subjects and bodies, lookup results, service status and relative visit timing. It [chooses priority, route and owner](src/review-prompt.txt), explains its decision and writes the draft in the customer’s language when appropriate.
3. Python matches the returned case keys and fills in booking facts from the source record. It withholds drafts with invented numbers or missing fields. It can’t verify every sentence. In the saved run I checked all six scheduled drafts against the exported dates and slots. Neither pending case claimed a visit date.

**Use fictional data for evaluation.** The sample’s contact numbers, identity number and references are masked before inference. Masking can miss personal data. Only the fictional replay batches unrelated cases. Mailbox mode isolates each conversation. The registered address stays out of the model input and review queue.

### Where to start in the code

[app.py](app.py) chooses the input mode. The [mailbox worker](src/worker.py) coordinates independent [mail](src/imap_smtp.py) and [ticket](src/ticket_api.py) connectors. Both the local replay and worker call [`review_batch()`](src/triage.py). The `ReviewProvider` interface lets [offline tests](tests/test_triage.py) exercise the same safeguards as the live model.

Local replay batches up to 25 cases per request. [The response schema](src/review.schema.json) defines the fields. `validate_reviews()` matches answers by case key, so a reordered response is safe. A missing or repeated key stops the run before saving. When only a draft fails a booking check, `assemble()` keeps the case for manual review and records why. The [browser](web/app.js) keeps human edits separate from the original suggestions.

## What I’d change first

I’d run the pilot in preview against Kelvin’s test systems and compare every proposed reply with an agent’s decision. The ticket read, mailbox check and SMTP send are separate operations. A change can still arrive between them. Before enabling delivery I’d ask whether the provider can reserve a conversation and reject a reply against an outdated booking version.

At 1,800 emails a week, two minutes of review per email would take **20 hours per agent per week** across three agents. I’d add a shared queue with restricted access, retention controls and acknowledgement of urgent cases. During the pilot I’d measure handling time, corrections, missed escalations and incorrect disclosures.

For a rough API budget, assume 1,000 input and 250 output tokens per email. At [Luna’s standard rates](https://developers.openai.com/api/docs/models/gpt-6-luna) of $0.10 and $0.50 per million tokens respectively, that’s **about $0.41/week** for inference. I’d allow another $40/month for hosting, storage and monitoring. These estimates exclude staff time, integration work and existing licenses.
