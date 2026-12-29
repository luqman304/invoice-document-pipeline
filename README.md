# Supplier invoices, from inbox to accounting

Invoices arrive in a Google Drive folder or under a Gmail label. This service reads each one, checks it, and writes the
clean ones to Google Sheets and QuickBooks. Anything doubtful waits on a review page, with the document beside the fields and
the exact reason. A duplicate is never written twice.

The company, **Atelier Lumen**, its suppliers and every invoice in this repository are fictional.

**Live:** https://invoice-document-pipeline.onrender.com (free hosting: the first visit can take a minute)

## What it looks like

![An invoice whose total is wrong by 10 euros: the document, the reason, and the field in question marked](docs/screens/review.jpg)

| A clean invoice is approved by itself | What Slack, QuickBooks and the sheet received | On a phone |
|---|---|---|
| ![A clean invoice is approved by itself](docs/screens/sent.jpg) | ![What Slack, QuickBooks and the sheet received](docs/screens/outside.jpg) | ![On a phone](docs/screens/suppliers-phone.jpg) |

These are screens of the live demo. Google, Slack and QuickBooks are stand-ins there, and a simple program reads the typed PDFs instead of an AI.

## How it works

```mermaid
flowchart LR
  A[Drive folder] --> N[n8n<br/>every minute]
  B[Gmail label] --> N
  N --> S[Service<br/>keeps the original]
  S --> O[OCR<br/>scans and photos only]
  O --> M[Claude<br/>copies the fields]
  M --> R{Checks}
  R -->|all pass| D[Approved]
  R -->|any doubt| Q[Review page<br/>+ Slack message]
  Q -->|approve or correct| D
  D --> G[Google Sheet, CSV]
  D --> K[QuickBooks bill]
```

The AI only copies what is printed. Code does the arithmetic and makes the decision.

| Check | Example of the reason shown |
|---|---|
| Totals | Net 144.80 plus VAT 28.96 is 173.76, but the total says 183.76. |
| Lines and VAT | 20% of 105.80 is 21.16, but the VAT line says 22.16. |
| Duplicate | Invoice NW-88213 from this supplier was already received (document 4). |
| Supplier | Delta Signs SAS is not in the supplier list. |
| Bank account | The bank account is not the one on file for this supplier. |
| Reading | Due date cannot be read with certainty. |
| Invented values | Invoice number FM-2026-1107 was not found in the text of the document. |
| Dates, currency, amount | The total is above 5000.00, so a person has to approve it. |
| Not an invoice, or damaged | This file cannot be read: the PDF is damaged or protected by a password. |

| Part | File |
|---|---|
| Steps and decisions | [`pipeline.py`](src/invoices/pipeline.py) |
| Checks | [`rules.py`](src/invoices/rules.py) |
| Instructions to the AI | [`extract.py`](src/invoices/extract.py), [`model.py`](src/invoices/model.py) |
| Output formats | [`export.py`](src/invoices/export.py), [Business Central field table](docs/business-central-mapping.md) |
| Review pages | [`app.py`](src/invoices/app.py) |
| n8n intake | [`n8n/build.mjs`](n8n/build.mjs), readable copies in [`n8n/workflows`](n8n/workflows) |

## How it fails

| If this breaks | This happens |
|---|---|
| A file is damaged, locked, empty or too large | It is flagged and logged. The next document continues. |
| OCR | The AI reads the picture directly. Staff are told. |
| The AI service | Documents wait and are tried again for about an hour, then go to review to be typed in. |
| The AI returns something unusable | One more try, then review. |
| Google Sheets or QuickBooks | Approved invoices are kept and written later, once. |
| One check of the folder is still running when the next one starts | The same file may be handed over twice. It is stored and written once. |
| QuickBooks does the work but the answer is lost | The retry carries the same request id, so there is one bill. |
| This service | Files stay in the folder or label. n8n tries every minute and Slack is told once per half hour. |

Known limits:

- Credit notes are never sent to QuickBooks. After approval, staff are asked to enter them by hand.
- In QuickBooks, VAT is booked as a line on its own account, not through the regional tax engine. Agree this with the accountant.
- The Business Central output is a file in the right format. Nothing is sent to Business Central.
- Everyone shares one password. The name typed at sign-in is recorded with each decision, but it is not verified.
- If one attachment of an email keeps failing, the email stays under its label until that is solved.

## Try it on your computer

No accounts needed. Every outside service is replaced by a stand-in, and the AI's answers are prepared.

```bash
python3.11 -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/python -m sandbox.run
```

Open http://127.0.0.1:8010 and sign in with any name and the password `sandbox-admin`.

### The live demo

https://invoice-document-pipeline.onrender.com runs the same program with sample data, made for visitors: everybody gets a private copy
without signing up, and it is deleted after 30 minutes without use. Three new invoices can be sent in. Without an AI key, a simple program reads typed PDFs; scans and photos go to a person.

To run it yourself:

```bash
.venv/bin/python -m demo.live
```

Open http://127.0.0.1:8051. It fits a free server with 512 MB of memory; [`render.yaml`](render.yaml) has the settings for Render. With
`ANTHROPIC_API_KEY` set, Claude does the work, and all visitors together can spend at most `DEMO_DAILY_USD` per day (1 dollar).

## Set up for a client

You need a server with Docker and Node 20+, and a domain name. All accounts must belong to the client.

| Account | Used for | Where to get the key |
|---|---|---|
| Anthropic | Reading the fields | console.anthropic.com. The default model needs 30-day data retention; see below. |
| Mistral or Azure | OCR of scans and photos | console.mistral.ai, or a Document Intelligence resource in Azure |
| Google Cloud | Sheet, Drive, Gmail | A service account for the Sheet, and an OAuth client (web) for Drive and Gmail |
| Slack | Alerts and review messages | A bot with `chat:write`, invited to the channel |
| QuickBooks | Bills | developer.intuit.com. Optional. Start with the sandbox company. |

1. `cp .env.example .env` and fill it in.
2. Create an empty Google Sheet and share it with the service account's address as editor. The tabs are created for you.
3. Create two Drive folders (new, done), two Gmail labels, or both. Put their ids or names in `.env`.
4. In the Google OAuth client, add the redirect address `http://localhost:5678/rest/oauth2-credential/callback`.
5. Edit `config/pipeline.json` and `config/suppliers.json`. Set `sample_data` to `false`.
6. `scripts/deploy.sh --credentials`
7. Open n8n (through an SSH tunnel if it is on a server), go to Credentials, *Invoices: Google sign-in*, and press Connect.
8. Drop one invoice in the folder and watch it appear.

To stop reading new documents, unpublish the two *From the...* workflows in n8n. Nothing in the folder is lost.

### Settings

| Setting in `config/pipeline.json` | Meaning |
|---|---|
| `model`, `effort` | Claude model and how hard it thinks. `claude-opus-5-6` requires 30-day retention at Anthropic. Use `claude-opus-5-5` if the client has a zero-retention agreement. |
| `ocr` | `mistral`, `azure` or `none` |
| `rounding_tolerance` | Largest difference accepted in totals |
| `auto_approve_limit` | Above this total, a person always approves |
| `currencies`, `vat_rates` | Anything else is flagged |
| `max_age_days`, `max_pages` | Limits for old invoices and long files |
| `quickbooks` | Default expense account, VAT account, and whether the company uses several currencies |
| `summary_hour` | When the daily summary goes to Slack and the *Daily* tab |

Suppliers in `config/suppliers.json` are loaded at the first start. After that, edit them on the Suppliers page.

## Tests

```bash
.venv/bin/python -m pytest                                      # 41 tests, about 15 seconds
N8N_BIN=/path/to/n8n PYTHON=.venv/bin/python node --test n8n/intake.test.mjs   # real n8n and the real service, about 1 minute
```

[The check on GitHub](.github/workflows/ci.yml) repeats all of them and starts the demo in a container with the memory and
processor of a free server.

| Test set of 21 documents, stand-ins for all services | Result |
|---|---|
| Ended where they should | 21 of 21 |
| Approved without a person | 12 |
| Flagged, each with the right reason | 9 |
| Written twice | 0 |

The set has three layouts, French and English, a blurry scan, a phone photo, a duplicate, a wrong total, a delivery note and
a corrupted PDF. Results: [`test-set.json`](tests/results/test-set.json).

**Not measured yet: reading accuracy.** In these tests the AI is a stand-in that already knows each document. To measure the
real one, set the Anthropic and OCR keys and run:

```bash
.venv/bin/python -m scripts.accuracy
```

It compares every field with what is printed and writes `docs/accuracy.md`, by field and by type of document. The goal is
95% on clean documents. Also not tried yet: live Google, Slack, QuickBooks, Mistral and Azure accounts. The Docker image is built and tested on GitHub, but a full
client installation with `docker compose` has not been run.

**Time saved.** The Report page shows the measured minutes per review. For the comparison, time the same person typing ten
of the same invoices by hand.

## Handover

- [ ] All accounts and the server are in the client's name
- [ ] Passwords in `.env` replaced, file readable only by the server's user
- [ ] Accuracy measured on at least 20 of the client's own invoices
- [ ] Accountant has agreed on accounts and VAT treatment
- [ ] Supplier list checked, bank accounts confirmed
- [ ] Two people can use the review page and know what each flag means
- [ ] Data processing agreements signed with Anthropic and the OCR provider
- [ ] Backup of the `data` volume tested. It holds the originals and the record of every decision.
