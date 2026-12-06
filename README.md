# Cash Management Program: Restaurant Cash Tracking Prototype

[![tests](https://github.com/mwong3490-ctrl/Final-Project/actions/workflows/tests.yml/badge.svg)](https://github.com/mwong3490-ctrl/Final-Project/actions/workflows/tests.yml) ![Python 3.10–3.13](https://img.shields.io/badge/python-3.10%E2%80%933.13-blue) [![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

Author: Matthew Wong · CEN 4010 Principles of Software Engineering · Repository: https://github.com/mwong3490-ctrl/Final-Project · **[Final report (PDF)](docs/final-report.pdf)**

Cash goes missing at the restaurant where I work, and no one can say why. This prototype tracks every payment from the moment a party sits down to the owner's weekly report:

- **Mistakes are caught when a payment is entered**, not hours later when the drawer is counted.
- **Every gap stays open** until a manager writes down what happened.
- **No one can approve their own correction.** A second person must approve every change to the money records.
- **AI points out likely mistakes** (and, when the optional language model is on, explains them in plain words), but a person makes every decision.

**Try it in one minute** (Python 3.10+, nothing to install):

```
python -m cashtrack demo                          # five-day story in the terminal
python -m cashtrack serve                         # staff screens in your browser
python -m unittest discover -s tests -t tests     # 85 tests
```

![Restaurant cash tracking reference architecture: payments are captured and checked during service, then reconciled, reviewed and approved after service. Orange hexagons CP1 to CP5 are control points.](docs/architecture.png)

*The architecture. Orange hexagons (CP1–CP5) are control points, where a rule or a named person must approve before anything moves on.*

**Contents:** [Documents](#how-the-project-documents-fit-together) · [1. Problem](#1-the-problem) · [2. Workflow](#2-the-workflow-and-what-the-prototype-does-at-each-step) · [3. Run it](#3-run-it) · [4. How it is built](#4-how-it-is-built) · [5. Testing](#5-requirements-and-testing) · [6. Design decisions](#6-design-decisions) · [7. Changes](#7-changes-from-the-assignment-2-report) · [8. Limitations](#8-limitations) · [9. How AI was used](#9-how-ai-was-used) · [10. License](#10-license-and-contributing)

## How the project documents fit together

Each document starts where the last one ends, and they all use the same IDs.

| Step | Document | Question it answers | New IDs |
|---|---|---|---|
| 1 | [Final report](docs/final-report.pdf), Section 1: problem, stakeholders and [scenario diagram](docs/scenario.png) | Who has the problem, and at what step does it happen? | Workflow steps 1–7 |
| 2 | [Final report](docs/final-report.pdf), Sections 1.3 and 3: existing products and requirements tables | What do current tools miss, what must the system do, and how do we check it? | REQ-01–10 (functional), NFR-01–08 (nonfunctional) |
| 3 | [Reference architecture](docs/architecture.png) | Which parts and control points meet the requirements? | CP1–CP5 |
| 4 | This README | What was built, how to run it, and what design choices were made | — |
| 5 | [docs/TRACEABILITY.md](docs/TRACEABILITY.md) | For each requirement: which part, which code, which test, and what result | — |

## 1. The problem

At the restaurant where this project started, the register was sometimes short by more than the owners allowed, and no one could explain why. Payments come in as cash, card, check and e-pay from 11 am to 11 pm. They are counted by hand, and paper receipts get lost. Restaurants make little profit, so even a small loss can mean fewer hours for staff, late payments to vendors and the landlord, and an owner who thinks there is more money to grow the business than there really is.

On November 24, 2026, I talked with my General Manager about the shortages. She said the restaurant relies on Toast to track its income, but Toast does not catch mistyped payments. A mistyped payment leads to faulty information, and over time that can cause long-term harm to the location. The drawer is still counted by hand, and shortages still go unexplained. That is the part this project adds, and it is meant to work alongside Toast, not replace it (see [Design decisions](#6-design-decisions)).

### Stakeholders

| Stakeholder | Part in the problem | What they do in the prototype | Demo account |
|---|---|---|---|
| Owner | Makes decisions from the numbers; takes the risk | Reads the weekly report, approves corrections | Pat: `owner` / 4321 |
| General manager | Provides and checks the numbers; makes decisions from them | Closes the day, handles escalations, approves corrections | Morgan: `gm` / 1111 |
| Receptionist | Seats guests | Runs the table board and waitlist, counts the drawer, sees escalations | Riley: `host` / 2222 |
| Servers | Take orders and payments, where most typing mistakes happen | Enter orders and payments; see only their own tables | Sam: `sam` / 3333, Dana: `dana` / 4444 |
| Employees, vendors, landlord | Are paid from the cash; hurt when the numbers are wrong | Shown as money out (payroll, vendor bills, rent) in the report | — |

## 2. The workflow and what the prototype does at each step

The rows follow the front-of-house steps from the report (steps 1–7), then the after-service steps this solution adds. The [scenario diagram](docs/scenario.png) shows the same steps and where the cash problem starts.

| Workflow step | What the system does | Requirements | Control point |
|---|---|---|---|
| 1. Waitlist → greeting → seating | Live table board (open / seated / needs reset). Each seating records which receptionist gave which party to which server, and when. | REQ-06, REQ-07, NFR-03 | CP1 |
| 2. Taking the order | Orders are entered for the table. | — | CP1 |
| 3–5. Drinks, food, check-ins | Not tracked: no money changes hands here. | — | — |
| 6. Bill → payment | Giving the bill sets the total. Takes cash, card, check and e-pay. **Each payment is checked before it is saved**: a missing payment type, a check whose bill was not given, or a check that is already paid is blocked. Paying too much, paying only part, or a possible double payment shows a warning the person must confirm. A digital receipt is always saved. | REQ-01, REQ-02, REQ-03 | CP2 |
| 7. Clearing the table | A table that still owes money cannot be freed unless someone confirms a warning. | REQ-03 | CP2 |
| End of day | Compares checks billed with payments recorded, and the counted drawer with starting cash plus cash payments. Any gap over $1.00 goes to an escalation list that the receptionist and manager can both see. Even a day that balances still needs a manager to review it. | REQ-04, REQ-05, NFR-04 | CP3 |
| Corrections | One person asks for a correction and a *different* manager or owner approves it. The old version is kept, and the audit log records who changed what and when. | REQ-09, REQ-10, NFR-08 | CP4 |
| Owner's report | Money in, money out and net change in plain sentences. Marked **Final** only when every day is signed off; otherwise **Candidate**. | REQ-08, NFR-05 | CP3 |
| AI advisor | Points out likely typos (for example $252.50 for a $25.25 check), unpaid checks and drawers that keep coming up short, and predicts cash for the next 7 days. Each suggestion shows how sure it is. When turned on, Claude (a language model) adds a plain-words explanation of each finding. A person accepts or rejects it, and accepting a fix only *asks* for a correction. | NFR-07, NFR-05 | CP5 → CP4 |

## 3. Run it

Needs Python 3.10 or newer (tested on 3.13). Nothing else needs to be installed.

```
python -m cashtrack serve                # browser prototype at http://127.0.0.1:8000
python -m cashtrack demo                 # narrated end-to-end run in the terminal (in memory)
python -m unittest discover -s tests -t tests
```

### The browser prototype

`serve` opens the staff screens in your browser. The first time, it creates `cashtrack.db` with the demo accounts, six tables, four days of past data (one with a $15 drawer shortage) and three parties on today's waitlist. Later runs use the same file; delete it to start fresh. Each person sees only the screens their role allows.

To see the checks working, open two browsers (or one normal and one private window) and sign in as different people:

1. **Riley (`host`/2222)** seats Garcia at T1 with Dana. Dana's board updates within 3 seconds (REQ-06, REQ-07).
2. **Dana (`dana`/4444)** opens T1, adds items and gives the bill. She types the cash as $342.50 instead of $34.25: the payment is held with a warning and nothing is saved until she confirms or fixes it (CP2).
3. After she saves the typo, **Morgan (`gm`/1111)** asks for a correction on the Payments screen. Morgan cannot approve it on the Corrections screen; **Pat (`owner`/4321)** can (CP4).
4. At closing, Riley counts the drawer and Morgan runs the end-of-day check. Any gap goes to the escalation list and stays there until Morgan writes what happened (REQ-04, REQ-05).
5. Pat reads the Owner's report: **Candidate** until every day is signed off, then **Final** (REQ-08). The Audit log shows every step, including blocked attempts.

Options: `--db path`, `--port 8001`, `--no-browser`. The server only accepts connections from this computer (127.0.0.1).

### Turning on the language model (optional)

The advisor's rules work without it. To have Claude explain each finding in plain words:

```
pip install anthropic
ant auth login                     # or set ANTHROPIC_API_KEY
set CASHTRACK_AI=claude            # PowerShell: $env:CASHTRACK_AI="claude"   macOS/Linux: export CASHTRACK_AI=claude
python -m cashtrack serve
```

Each suggestion on the Advisor screen then shows an "In plain words" note under the rule's finding. If Claude can't be reached, the note is simply left out. This uses the Claude API, which is billed by usage. The demo, tests and screenshots in this repo were made with it turned off; the automated tests use a fake model instead (`tests/test_explainer.py`).

### What the screens look like

| A mistyped payment is held (CP2) | A short drawer is escalated (CP3, CP4) | The owner's report in plain words |
|---|---|---|
| [![Payment warning: $252.50 entered for a $25.25 check is held until the server corrects or confirms it](docs/screenshots/payment-warning.png)](docs/screenshots/payment-warning.png) | [![Close of day: the drawer is $20.00 short, so the day is Escalated and stays in the queue](docs/screenshots/escalation.png)](docs/screenshots/escalation.png) | [![Owner's report marked Candidate, with money in, money out and the cash position in sentences](docs/screenshots/owner-report.png)](docs/screenshots/owner-report.png) |

### The terminal demo

To keep the demo's database and look through it afterward (the demo will not overwrite an existing file, so delete `demo.db` to run it again):

```
python -m cashtrack demo --db demo.db
python -m cashtrack report --db demo.db --user owner --pin 4321 --start 2026-11-30 --end 2026-12-04
python -m cashtrack audit  --db demo.db --user owner --pin 4321
python -m cashtrack board  --db demo.db --user host  --pin 2222
python -m cashtrack queue  --db demo.db --user host  --pin 2222
```

### What the demo shows

The demo runs four normal days, then walks through a fifth. On that day a server types a cash payment ten times too high ($252.50 for a $25.25 check) and clicks past the warning, and $20 goes missing from the drawer because of a mistake making change. The output is split into numbered sections, and each one shows one part of the system catching its part of the problem:

| Demo section | What to look for | Proves |
|---|---|---|
| 1 | Every seated party shows which receptionist handed it to which server | REQ-06, REQ-07 |
| 2 | Each bill sets the check total that payments are compared to | CP2 |
| 3 | A missing payment type is blocked; the $285.00 typo gets a warning and is fixed; the $252.50 typo is saved only after the warning is clicked past | CP2, REQ-01–03 |
| 4 | Sam cannot open Dana's payment or close the day | CP1, NFR-01 |
| 5–6 | The close is off by $227.25 (payments vs checks) and $247.25 (drawer); the day goes to the list the receptionist sees. The week's bills (payroll, produce) are entered as money out | REQ-04, REQ-05 |
| 7 | The advisor finds the decimal mistake; the GM accepts it, but the payment does not change yet | CP5, NFR-07 |
| 8 | The GM cannot approve their own request; the owner approves it, and version 1 is kept | CP4, REQ-09 |
| 9 | Only the real $20 shortage is left, and the day stays Escalated until someone writes what happened | REQ-05, NFR-08 |
| 10 | The owner's report is marked Final and explains both shortages in plain words | REQ-08, NFR-05 |
| 11 | The audit trail shows the corrected payment's old value, new value, who changed it and when | REQ-10 |

**Why the forecast and the report disagree.** The forecast in section 7 predicts about $396 for the next 7 days. The owner's report in section 10 works out to about $78 for 7 days. The gap is mostly the $227.25 typo: the advisor runs *before* the typo is fixed, because finding it is the advisor's job. That is why the forecast has a wide range (−$408 to $1,200) and a low-confidence label: it is only a suggestion.

## 4. How it is built

Each part of the [architecture diagram](docs/architecture.png) at the top of this page is one module:

| Diagram part | Module | Notes |
|---|---|---|
| Staff UI | `web.py`, `cli.py`, `demo.py` | Browser screens for each role (`serve`), plus the command line and narrated demo |
| CP1 Access control | `access.py` | Roles, PIN sign-in, permission checks; blocked attempts are logged |
| Table and waitlist | `floor.py` | Table board, waitlist, seating handoff |
| Order entry / POS | `orders.py` | Orders and bills |
| Payment capture, CP2 Validation | `payments.py` | Checks every payment before saving; stores receipts |
| Transaction database, receipt store, audit log | `db.py`, `context.py` | SQLite tables; triggers block edits that skip CP4 |
| Reconciliation engine, CP3, escalation queue | `reconciliation.py` | A day with a gap over $1.00 is escalated automatically; a balanced day waits for CP3 review |
| CP4 Named approval | `corrections.py`, `reconciliation.resolve` | Two-person rule; closing an escalation needs a written note |
| Reports and dashboard | `reports.py` | Money out, cash-flow report, audit trail |
| AI advisory service, CP5 | `advisory.py`, `explainer.py` | Anomaly rules and a forecast with confidence; optional Claude explanation; accept or reject |
| Card processor, bank feeds, accounting, payroll | — | Not connected (see Limitations) |

`tracker.py` connects all the services into one `CashTracker` object. In `tests/`, each requirement has a test class named after its ID (for example `REQ03ValidationAtPointOfInput`).

## 5. Requirements and testing

Every requirement from the report has an automated test that checks the report's "Expected Evidence / Test Result", except for the two parts that were not built: encryption (NFR-02) and the user test (NFR-05). [docs/TRACEABILITY.md](docs/TRACEABILITY.md) traces each one from requirement to part, code, test and result.

| | Met | Partly met | Total |
|---|---|---|---|
| Functional (REQ-01–10) | 10 | 0 | 10 |
| Nonfunctional (NFR-01–08) | 6 | 2 (NFR-02 encryption, NFR-05 usability test) | 8 |

All 85 tests pass (`python -m unittest discover -s tests -t tests`). GitHub runs them, plus the demo, on every push on Python 3.10–3.13 under Windows and Linux ([latest runs](https://github.com/mwong3490-ctrl/Final-Project/actions/workflows/tests.yml)).

## 6. Design decisions

- **Why not use the POS's own cash tools or a spreadsheet?** Section 1.3 of the report compares Toast, Square and a hand-kept spreadsheet. Toast and Square already handle drawer counts, and both have their own AI advisors. But in their help pages I found nothing that checks each payment against its bill as it is typed in, keeps a missing-money problem open until someone explains it, or stops one person from both asking for and approving a correction. The register is usually short because of small human mistakes, not missing features. So the design focuses on *where* mistakes are caught (CP2 when entered, CP3/CP4 at closing) and *who* is responsible. The software suggests and a named person decides; the system never changes or clears a money record by itself (REQ-05, REQ-09, NFR-07, NFR-08).
- **Two-person rule for corrections.** The person who asks for a change cannot approve it. The database also enforces this: a trigger blocks any change to a payment that is not linked to a correction approved by a second person, and other triggers stop saved payments and the audit log from being edited or deleted. These triggers stop accidents and quick edits made with a database tool. They do not stop someone who has a copy of the file, because SQLite lets that person remove a trigger first (see Known weak points below).
- **Escalations never close on their own.** Even if the numbers balance after a fix, the day stays Escalated until someone writes what happened. That note is what the owner needs to stop the same loss from happening again.
- **The advisor only looks at patterns.** It reports that the drawer was short on several days and suggests changing how things are done. On purpose, it does not rank staff by how often they worked during shortages. With only a few weeks of data, that ranking would not be reliable and could unfairly blame an employee. Looking into it is left to people.
- **Rules find the problem; the language model explains it.** The advisor's AI has two parts. Anomaly rules and a statistical forecast find each problem and give a confidence, so every finding can be checked by hand. Claude then explains the finding in plain words for staff without an accounting background (NFR-05). Claude never decides anything: its note is shown next to the finding, not instead of it, and a person still accepts or rejects (CP5). It only sees the finding's text (table numbers and amounts, no staff names), and a note that mentions any number not in the finding is thrown away, so it cannot invent an amount. If Claude is off or unreachable, the advisor works exactly as before.
- **Money is stored as whole cents**, so totals never go off because of rounding.
- **The business day ends at 4 a.m.** A drawer count, close or report made at 00:30 with no date given counts for the night that is ending, not the next day. Payments are also dated by the order's business day, so a check paid after midnight still matches the day it was served.
- **Wrong PINs lock the account.** After 5 wrong PINs within 15 minutes, that username is blocked, even with the right PIN, until 15 minutes after the first wrong try. A correct sign-in resets the count. Without this, a 4-digit PIN could be guessed in about 16 minutes.
- **Redirects stay on the site.** Forms include a "go back to" path. Only paths on this site are followed, so a fake link cannot send staff to another site after they sign in.

## 7. Changes from the Assignment 2 report

- **Nonfunctional IDs.** The first version of the report called the nonfunctional requirements REQ-01–08. The updated report and this repo call them NFR-01–08, in the same order (NFR-01 Privacy … NFR-08 Retained Human Authority), so they are not mixed up with the functional requirements.
- **REQ-09 is stricter.** The report lets a receptionist, server or owner give final approval. The prototype lets only a manager or owner approve, and never the person who asked for the change, because a server approving a fix to their own payment would defeat the purpose.
- **REQ-06 is faster than required.** The report allows up to a 30-second delay. Every screen reads the same database, so a change shows up the next time anyone looks.
- **Order entry is included.** The report says this information comes from the POS system. Since there is no POS to connect to, the prototype has its own order entry, which gives CP2 the bill total to check payments against.
- **Time period.** The report describes the benefit over one month. The demo covers five business days, which is enough to show a drawer shortage happening again.

## 8. Limitations

- **Encryption of stored and sent data (NFR-02) is not built.** The prototype uses a local SQLite file and does not send data over a network. A real system would need an encrypted database (for example SQLCipher or full-disk encryption) and TLS 1.2+ for the links to the card processor and bank. Only the PINs are protected (salted PBKDF2).
- **Outside systems are not connected**: the card processor, bank feeds, payroll and accounting export from the architecture diagram. Payments are entered as already approved.
- **One register, one computer.** The browser prototype runs on one machine (127.0.0.1) and handles one request at a time. It has no HTTPS, and sign-ins last until the server stops. Tablets on a restaurant network would need a hosted server with TLS. "Real time" here means every screen reads the same database, and the table board refreshes every 3 seconds. Speed was measured on one machine, not over a network.
- **The readability goal (90% of non-financial users) needs a real test with users.** The automated test only checks for a plain-language net-position sentence and that no accounting terms are used.
- Correcting a payment after its day is closed changes the reports but not that day's closing check. A real system should reopen that day for review.
- Sales tax, discounts, voids, refunds and cash tips paid out of the drawer are not included.
- **The language-model explanations have not been run against the live Claude API.** No API key was available, so they were checked only with a fake model in the tests. The rules, confidence levels and accept-or-reject step work without them.

### Known weak points

A security review by Claude AI found these eight. The first three are fixed and tested in `tests/test_hardening.py`. The other five are known limits that a real system would need to fix.

| Weak point | Status |
|---|---|
| No limit on wrong PINs | Fixed: 5 wrong PINs lock the account for 15 minutes |
| A count made after midnight went to the next day and caused a false "over" escalation | Fixed: the business day ends at 4 a.m. |
| A form's "go back" link could send staff to another site | Fixed: only paths on this site are followed |
| Anyone with the database file can remove the triggers and change payments, approvals or the audit log | Known. The triggers stop accidents, not a determined insider with the file. A real system would use a database server that does not let the app change its triggers, or a hash-chained audit log that an outside copy can check |
| The demo and prototype accounts use PINs shown in this README, and there is no screen to add staff or change PINs | Known. For demonstration only |
| Sign-ins never expire, there is no HTTPS, and the server handles one request at a time | Known (see One register, one computer, above) |
| A correction after a day is closed does not reopen that day | Known (see above) |
| `--pin` on the command line is saved in shell history | Known. Leave out `--pin` and the CLI asks for it without showing what you type |

## 9. How AI was used

I used Claude Code (an AI coding assistant) as an assistant. Its output was treated as a draft and checked before it was kept.

| Work | What the AI did | What happened to it |
|---|---|---|
| Code and tests | Drafted the modules and tests from my Assignment 2 requirements and architecture | The full test suite and the demo were run after each change; all 85 tests pass |
| Security review | Found eight weak points | I did not accept all of them: I had the three that affect day-to-day use fixed, with new tests, and chose to list the other five as known limits because they need a hosted server (see Known weak points) |
| Language-model explainer | Drafted `explainer.py` and its tests, so staff without an accounting background get each finding in plain words (NFR-05) | Kept behind CP5 with a number check and an off switch; not run live, because I had no API key for the demo |
| Documentation | Drafted this README and [docs/TRACEABILITY.md](docs/TRACEABILITY.md) | This README was rewritten in simpler words |
| Choosing how to add AI | Offered three options: only reword the docs, have Claude explain the advisor's findings, or train a small machine-learning model | I rejected training a model, because five days of demo data is too little to make it meaningful and it would be harder to explain to a manager. I also rejected only rewording the docs, because the project would still have no language model. I chose Claude explanations, which keep a person in charge of every decision |

## 10. License and contributing

Released under the [MIT License](LICENSE). See [CONTRIBUTING.md](CONTRIBUTING.md) for how to set up, test and propose changes.
