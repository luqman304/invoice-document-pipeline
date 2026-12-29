# Case study: "I type the same invoice into two systems"

*Demonstration project. Atelier Lumen is a fictional company and all invoices are sample data.*

**The problem, in the owner's words.** "Invoices come by email, by post and as phone photos. Someone types each one into a
sheet and again into the accounts. Last year we paid the same invoice twice."

**Before.** One person opened each PDF, typed ten fields and the lines, and checked the totals when there was time.

**What was built.** Invoices dropped in a folder or labelled in Gmail are picked up within a minute. The supplier, number,
dates, lines, VAT and totals are read in French or English. Code then checks the arithmetic, the supplier, the bank account
and whether the number has been seen before. Clean invoices go straight to the sheet and to QuickBooks. The rest wait on one
page, next to the picture of the document, with the reason in one sentence. Approving takes one click, and every correction
is recorded.

**How it fails safely.** We dropped a corrupted PDF into the folder. It was flagged and logged, and the next invoice went
through. We also cut QuickBooks off after it had saved a bill but before it answered. The retry did not create a second one.

**Measured on 21 test documents, in a test environment with simulated outside services.**

| | |
|---|---|
| Documents that ended where they should | 21 of 21 |
| Approved without a person | 12 |
| Flagged with the right reason | 9 of 9 |
| Written twice | 0 |
| Reading accuracy with the real AI | Not yet measured |
| Minutes per invoice, by hand and with review | Not yet measured |

**Offer.** Test: 20 of your own invoices, with an accuracy report per field. Starter: full set-up for one inbox and one
accounting system, then a monthly care plan.

**Tools.** Claude, Mistral OCR or Azure Document Intelligence, Python, FastAPI, n8n, Google Sheets, QuickBooks.
