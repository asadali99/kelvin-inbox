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

| Mode | Reads | Delivery |
| --- | --- | --- |
| `local` | Fictional inbox and tickets from `local.input` | Review only |
| `sandbox` | Standard email files in `private/mailbox/inbox/` | Eligible replies go to `private/mailbox/outbox/` as threaded `.eml` files. No SMTP. |
| `live` | Unread messages over IMAP, without marking them read | Preview by default. Set `live.autoReply` to `true` to enable eligible SMTP replies. |

Mailbox modes poll every `mailbox.pollSeconds` seconds. Add `--once` to process one poll and exit. `--demo` always bypasses connectors and the model. To exercise the full sandbox with generated mail, service records and a simulated model, run `python -m unittest tests.test_worker -v`.

### Independent ticket feed

Mailbox modes take service evidence from `mailbox.ticketsFile`, a UTF-8 CSV. Paths are relative to the repository root unless absolute. The example below shows the column names. Replace the sample values with current test records. Give every row the same offset-aware export timestamp and leave unscheduled dates and slots blank.

```csv
exported_at,ticket,product,status,visit_date,slot,verified_email
2026-12-11T07:00:00+05:30,SR-12345,Freezer,scheduled,2026-12-13,10:00-13:00,customer@example.invalid
```

Use an address verified independently in the service system. Refresh this file from a trusted source. The supplied JSON has no verified addresses. In sandbox mode use fictional emails with From, Date and Message-ID headers. Sandbox simulates sender authentication, and a fresh model run still requires model access.

### Live setup

1. Copy the config into the ignored `private/` directory. Set `mode` to `live`. Set `live.imapHost`, `smtpHost`, `folder` and `authServer` for a dedicated test mailbox. The example hosts cannot connect. The adapter supports IMAP over TLS, SMTP over TLS on port 465 and STARTTLS on 587.
2. Supply `MAIL_USER` and `MAIL_PASSWORD` through the environment. Use `MAIL_FROM` if the sending address differs from the login. This adapter requires a provider that permits password or app-password access. Never commit credentials.
3. Run `python app.py --config private/kelvin.json --once` with `autoReply` off first. The terminal prints the queue location. Omit `--once` for polling and the dashboard. Previously previewed messages stay unsent when delivery is enabled.

**Automatic delivery** requires a normal-priority model draft, a unique future booking, an exact registered address match and a trusted receiving server’s matching DMARC pass. Both the message and export must be recent (60 minutes by default). The worker rereads the booking before sending. Attachments, automated mail, ambiguous recipients, stale evidence and follow-ups to a previously handled thread require review.

The receiving server must strip forged [Authentication-Results headers](https://www.rfc-editor.org/rfc/rfc8601.html#section-5) and put its own result first. DMARC authenticates the domain. It cannot prove who controls an individual account. Keep sending disabled unless the mailbox administrator confirms this setup and the team has validated the pilot.

The [delivery journal](src/journal.py) under `output/local/` records each claim before SMTP. A timeout or interrupted send stays flagged for reconciliation. Check the mailbox before manually replying. Keep the journal across restarts. It contains review data and prevents replay. Browser edits never send or retry mail.

## How the decisions work

1. Python [looks up exact ticket references](src/tickets.py) and [groups related mail](src/triage.py) in time order. Only a unique match can link messages. Missing or duplicated ticket records stay separate. Each input ID appears once in `cases[].messages`, with its disposition and `reviewWith` ID.
2. [Luna](src/model.py) reads masked subjects and bodies, lookup results, service status and relative visit timing. It [chooses priority, route and owner](src/review-prompt.txt), explains its decision and writes the draft in the customer’s language when appropriate.
3. Python matches the returned case keys and fills in booking facts from the export. It withholds unsupported drafts, including those with invented numbers or missing fields. It can’t verify every sentence. I checked all six scheduled drafts against the exported dates and slots. Neither pending case claimed a visit date.

**Use fictional data for evaluation.** The sample’s contact numbers, identity number and references are masked before inference. Masking can miss personal data. Only the fictional replay batches unrelated cases. Mailbox mode isolates each conversation. The full ticket export stays local.

### Where to start in the code

[app.py](app.py) chooses the input mode. The [mail parser](src/mail.py) and [IMAP/SMTP adapter](src/imap_smtp.py) supply messages to the [mailbox worker](src/worker.py). Both the JSON adapter and worker call [`review_mail()`](src/triage.py). Its `ReviewProvider` interface lets [offline tests](tests/test_triage.py) exercise the same safeguards as the live model.

Local replay batches up to 25 cases per request. [The response schema](src/review.schema.json) defines the fields. `validate_reviews()` matches answers by case key, so a reordered response is safe. A missing or repeated key stops the run before saving. When only a draft fails a booking check, `assemble()` keeps the case for manual review and records why. The [browser](web/app.js) keeps human edits separate from the original suggestions.

## What I’d change first

Replace the service CSV with a direct read-only lookup that checks ownership and booking changes at delivery time. I’d also validate sender verification and threading against the client’s actual mail provider.

At 1,800 emails a week, two minutes of review per email would take **20 hours per agent per week** across three agents. I’d add a shared queue with restricted access, retention controls and acknowledgement of urgent cases. During the pilot I’d measure handling time, corrections, missed escalations and incorrect disclosures.

For a rough API budget, assume 1,000 input and 250 output tokens per email. At [Luna’s standard rates](https://developers.openai.com/api/docs/models/gpt-6-luna) of $0.10 and $0.50 per million tokens respectively, that’s **about $0.41/week** for inference. I’d allow another $40/month for hosting, storage and monitoring. These estimates exclude staff time, integration work and existing licenses.
