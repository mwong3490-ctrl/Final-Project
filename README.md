# Cash Management Program: Restaurant Cash Tracking Prototype

Author: Matthew Wong · CEN 4010 Principles of Software Engineering

This is a working prototype of the system described in *Cash Management Program, Assignment 2*. It follows each payment in a restaurant from the moment a party is seated to the owner's weekly report. Mistakes are caught when the payment is entered. A person, not the software, signs off on anything that changes the money records.

## How the project documents fit together

Each document picks up where the one before it stops, and they all use the same IDs.

| Step | Document | What it answers | IDs it introduces |
|---|---|---|---|
| 1 | Assignment 2 report: problem scenario, stakeholders and [scenario diagram](docs/scenario.png) | Whose problem is this, and where in the workflow does it happen? | Workflow steps 1–7 |
| 2 | Assignment 2 report: existing products and requirements tables | What do existing tools miss, what must the system do, and how will we know it does it? | REQ-01–10 (functional), NFR-01–08 (nonfunctional) |
| 3 | [Reference architecture](docs/architecture.png) | Which components and control points satisfy the requirements? | CP1–CP5 |
| 4 | This README | What was built, how to run it, and which design choices were made | — |
| 5 | [docs/TRACEABILITY.md](docs/TRACEABILITY.md) | For each requirement: which component, which code, which test, and what result | — |

## 1. The problem

At the restaurant where the project started, the register was sometimes short by more than the owners allowed with no employees being able to explain why. Payments come in as cash, card, check and e-pay from 11 am to 11 pm they are counted by hand, and paper receipts get lost. Restaurant margins are thin, so a small leak can mean employees get fewer hours, vendors and the landlord get paid late, and the owner thinks there is more money for expansion than there really is.

When I actually talked to my General Manager about this issue and hwo to solve it, She said avoiding problems like this is why we use a cashflow tracking program called toast. Toast is a system that has the same basic function of my project as it 

### Stakeholders

| Stakeholder | Role in the problem | What they do in the prototype | Demo account |
|---|---|---|---|
| Owner | Acts on the numbers; carries the risk | Reads the weekly report, approves corrections | Pat: `owner` / 4321 |
| General manager | Supplies and checks the numbers; acts on them | Closes the day, resolves escalations, approves corrections | Morgan: `gm` / 1111 |
| Receptionist | Seats guests | Runs the table board and waitlist, counts the drawer, sees escalations | Riley: `host` / 2222 |
| Servers | Take orders and payments, where most entry errors happen | Enter orders and payments; see only their own tables | Sam: `sam` / 3333, Dana: `dana` / 4444 |
| Employees, vendors, landlord | Get paid out of the cash; harmed when the numbers are wrong | Shown as money out (payroll, vendor bills, rent) in the report | — |

## 2. The workflow and what the prototype does at each step

The rows follow the front-of-house workflow from the report (steps 1–7), then the after-service steps the solution adds. The [scenario diagram](docs/scenario.png) shows the same workflow and where the cash problem comes from.

| Workflow step | What the system does | Requirements | Control point |
|---|---|---|---|
| 1. Waitlist → greeting → seating | Live table board (open / seated / needs reset). Each seating records which receptionist handed which party to which server, and when. | REQ-06, REQ-07, NFR-03 | CP1 |
| 2. Order taking | Orders are entered against the table. | — | CP1 |
| 3–5. Drinks, food, check-ins | Not tracked: no money changes hands in these steps. | — | — |
| 6. Bill → payment | Presenting the bill fixes the total. Accepts cash, card, check and e-pay. **The entry is checked before it is saved**: a missing method, a check whose bill has not been presented, or a check that is already paid is blocked; an overpayment, partial payment or possible duplicate shows a warning the person must acknowledge. A digital receipt is saved every time. | REQ-01, REQ-02, REQ-03 | CP2 |
| 7. Table clearing | A table with money still owed cannot be released without an acknowledged warning. | REQ-03 | CP2 |
| End of day | Compares checks billed with payments recorded, and the counted drawer with starting cash plus cash payments. Gaps over $1.00 go to an escalation queue that the receptionist and manager can both see. A balanced day still waits for a manager to review it. | REQ-04, REQ-05, NFR-04 | CP3 |
| Corrections | One person requests a correction and a *different* manager or owner approves it. The old version is kept and the audit log records who changed what and when. | REQ-09, REQ-10, NFR-08 | CP4 |
| Owner's report | Money in, money out and net change in plain sentences. Labeled **Final** only when every day has been signed off; otherwise **Candidate**. | REQ-08, NFR-05 | CP3 |
| AI advisory | Flags likely typing mistakes (for example $252.50 for a $25.25 check), unpaid checks and repeated drawer shortages, and gives a 7-day cash forecast. Each suggestion shows its confidence. A person accepts or rejects it, and accepting a fix only *requests* a correction. | NFR-07 | CP5 → CP4 |

## 3. Run it

Requires Python 3.10 or newer (tested on 3.13). No other packages are needed.

```
python -m cashtrack serve                # browser prototype at http://127.0.0.1:8000
python -m cashtrack demo                 # narrated end-to-end run in the terminal (in memory)
python -m unittest discover -s tests -t tests
```

### The browser prototype

`serve` opens the staff screens in your browser. The first run creates `cashtrack.db` with the demo accounts, six tables, four days of history (one with a $15 drawer shortage) and three parties on today's waitlist. Later runs reuse it; delete the file to start over. Each person sees only the screens their role allows.

To see the controls working, open two browsers (or one normal and one private window) and sign in as different people:

1. **Riley (`host`/2222)** seats Garcia at T1 with Dana. Dana's board updates within 3 seconds (REQ-06, REQ-07).
2. **Dana (`dana`/4444)** opens T1, adds items and presents the bill. She enters the cash as $342.50 instead of $34.25: the payment is held with a warning and nothing is saved until she confirms or fixes it (CP2).
3. Once she saves the typo, **Morgan (`gm`/1111)** requests a correction on the Payments screen. Morgan cannot approve it on the Corrections screen; **Pat (`owner`/4321)** can (CP4).
4. At close, Riley counts the drawer and Morgan runs the reconciliation. A gap goes to the escalation queue and stays there until Morgan writes what happened (REQ-04, REQ-05).
5. Pat reads the Owner's report: **Candidate** until every day is signed off, then **Final** (REQ-08). The Audit log shows every step, including refused attempts.

Options: `--db path`, `--port 8001`, `--no-browser`. The server listens on this computer only (127.0.0.1).

### The terminal demo

To keep the demo's database and look around afterwards (the demo will not overwrite an existing file, so delete `demo.db` to run it again):

```
python -m cashtrack demo --db demo.db
python -m cashtrack report --db demo.db --user owner --pin 4321 --start 2026-11-30 --end 2026-12-04
python -m cashtrack audit  --db demo.db --user owner --pin 4321
python -m cashtrack board  --db demo.db --user host  --pin 2222
python -m cashtrack queue  --db demo.db --user host  --pin 2222
```

### What the demo shows

The demo simulates four ordinary days, then narrates a fifth. On that day a server types a cash payment ten times too high ($252.50 for a $25.25 check) and clicks past the warning, and $20 goes missing from the drawer through a change-making mistake. The demo output is split into numbered sections, and each one shows a part of the system catching its part of the problem:

| Demo section | What to look for | Evidence for |
|---|---|---|
| 1 | Every seated party shows its receptionist → server handoff | REQ-06, REQ-07 |
| 2 | Each bill fixes the check total that payments are matched against | CP2 |
| 3 | A missing method is blocked; the $285.00 typo is warned and fixed; the $252.50 typo is saved only after the warning is clicked past | CP2, REQ-01–03 |
| 4 | Sam cannot open Dana's payment or run the close | CP1, NFR-01 |
| 5–6 | The close is out by $227.25 (payments vs checks) and $247.25 (drawer); the day goes to the queue the receptionist sees. The week's bills (payroll, produce) are entered as money out | REQ-04, REQ-05 |
| 7 | The advisor spots the decimal slip; the GM accepts it, but the payment is unchanged | CP5, NFR-07 |
| 8 | The GM cannot approve their own request; the owner approves it, and version 1 is kept | CP4, REQ-09 |
| 9 | Only the real $20 shortage is left, and the day stays Escalated until someone writes down what happened | REQ-05, NFR-08 |
| 10 | The owner's report is labeled Final and explains both shortages in plain words | REQ-08, NFR-05 |
| 11 | The audit trail shows the corrected payment's prior value, new value, editor and time | REQ-10 |

The forecast in section 7 says about $396 for the next 7 days (likely between −$408 and $1,200). The owner's report in section 10 shows a net change of $55.75 over 5 days, which is about $78 over 7. Most of the difference is the $227.25 extra from the typo: the advisor has to run before the typo is fixed, because spotting it is the advisor's job. The wide range and the low-confidence label show that the forecast is only advice.

## 4. How it is built

The code follows the [reference architecture diagram](docs/architecture.png) from the report. Orange hexagons are control points (CP1–CP5): a rule or a named person must approve before the flow continues.

![Restaurant cash tracking reference architecture](docs/architecture.png)

| Diagram component | Module | Notes |
|---|---|---|
| Staff UI | `web.py`, `cli.py`, `demo.py` | Browser screens for each role (`serve`), plus the command line and narrated demo |
| CP1 Access control | `access.py` | Roles, PIN sign-in, permission checks; refusals are logged |
| Table and waitlist | `floor.py` | Table board, waitlist, seating handoff |
| Order entry / POS | `orders.py` | Orders and bills |
| Payment capture, CP2 Validation | `payments.py` | Validation before every save; receipt store |
| Transaction database, receipt store, audit log | `db.py`, `context.py` | SQLite tables; triggers block edits that skip CP4 |
| Reconciliation engine, CP3, escalation queue | `reconciliation.py` | A day with a gap over $1.00 is escalated automatically; a balanced day waits for CP3 review |
| CP4 Named approval | `corrections.py`, `reconciliation.resolve` | Two-person rule; a resolution needs a written note |
| Reports and dashboard | `reports.py` | Money out, cash-flow report, audit trail |
| AI advisory service, CP5 | `advisory.py` | Suggestions with confidence; accept or reject |
| Card processor, bank feeds, accounting, payroll | — | Not connected (see Limitations) |

`tracker.py` wires the services together as one `CashTracker` object. In `tests/`, each requirement has a test class named after its ID (for example `REQ03ValidationAtPointOfInput`).

## 5. Requirements and validation

Every requirement from the report has an automated test that checks the report's "Expected Evidence / Test Result". The two exceptions are the parts that are not built: encryption (NFR-02) and the user test (NFR-05). [docs/TRACEABILITY.md](docs/TRACEABILITY.md) follows each one from requirement to component, code, test and observed result.

| | Met | Partly met | Total |
|---|---|---|---|
| Functional (REQ-01–10) | 10 | 0 | 10 |
| Nonfunctional (NFR-01–08) | 6 | 2 (NFR-02 encryption, NFR-05 usability test) | 8 |

All 74 tests pass (`python -m unittest discover -s tests -t tests`).

## 6. Design decisions

- **Why not the POS's own cash tools or a spreadsheet?** Section 5 of the report compares Toast, Square and a hand-kept spreadsheet. Toast and Square already handle drawer counts, and both keep their AI advisory. In their help pages, though, I found nothing that checks each payment against its bill as it is entered, keeps a discrepancy open until someone explains it, or stops one person from both requesting and approving a correction. The register usually comes up short through small human errors instead of through missing features. So the design concentrates on *where* errors are caught (CP2 at entry, CP3/CP4 at close) and on *who* is accountable. The software proposes and a named person decides; the system never fixes or clears a financial record on its own (REQ-05, REQ-09, NFR-07, NFR-08).
- **Two-person rule for corrections.** The person who asks for a change cannot approve it. The database enforces this too: a trigger blocks any update to a payment that is not tied to an approved correction from a second person, and other triggers stop saved payments and the audit log from being edited or deleted. These triggers stop accidents and quick edits made with a database browser. They do not stop someone who has a copy of the file, because SQLite lets that person drop a trigger first (see Known weak points below).
- **Escalations never clear themselves.** If the numbers balance after a fix, the day still stays Escalated until someone writes down what happened. That written note is what the owner needs to stop the same leak from recurring.
- **The advisor looks at patterns, not people.** It reports that the drawer was short on several days and suggests a process change. It deliberately does not rank staff by how often they were on shift during shortages. With only a few weeks of data that ranking would be unreliable, and it could unfairly accuse an employee. Investigating stays between people.
- **Plain statistics instead of a language model.** Every suggestion can be traced to a simple rule or average that a manager can check by hand, and its confidence is shown. A model-based service could replace `advisory.py` behind the same accept-or-reject step.
- **Money is stored as whole cents**, so totals never drift from rounding.
- **The business day runs until 4 a.m.** A drawer count, close or report made at 00:30 with no date given belongs to the night that is closing, not the next day. Payments are also dated to the order's business day, so a check paid after midnight still reconciles with the day it was served.
- **Wrong PINs lock the account.** After 5 wrong PINs within 15 minutes, that username is refused, even with the right PIN, until 15 minutes after the first of those attempts. A correct sign-in resets the count. Without this, a 4-digit PIN could be guessed in about 16 minutes.
- **Redirects stay on the site.** Forms carry a "go back to" path. Only a path on this site is followed, so a crafted link cannot send staff to another site after they sign in.

## 7. Changes from the Assignment 2 report

- **Nonfunctional IDs.** The first version of the report labeled the nonfunctional requirements REQ-01–08. The revised report and this repo call them NFR-01–08, in the same order (NFR-01 Privacy … NFR-08 Retained Human Authority), so they cannot be confused with the functional requirements.
- **REQ-09 is stricter.** The report allows a receptionist, server or owner to be the final approver. The prototype allows only a manager or owner, and never the person who asked for the change, because a server approving a fix to their own payment would defeat the control.
- **REQ-06 is faster than its target.** The report accepts a delay of up to 30 seconds. Every screen reads the same database, so a change shows up the next time anyone looks.
- **Order entry is built in.** The report says the information comes from the POS system. With no POS to connect to, the prototype has its own order entry, which gives CP2 the bill total to check payments against.
- **Time period.** The report frames the benefit over one month. The demo covers five business days, which is enough to show a drawer shortage repeating.

## 8. Limitations

- **Encryption at rest and in transit (NFR-02) is not implemented.** The prototype uses a local SQLite file and has no network layer. Production would need an encrypted database (for example SQLCipher or full-disk encryption) and TLS 1.2+ for the card-processor and bank-feed links. Only the PINs are protected (salted PBKDF2).
- **External systems are not connected**: the card processor, bank feeds, payroll and accounting export from the architecture diagram. Payments are entered as already authorized.
- **Single register, one computer.** The browser prototype runs on one machine (127.0.0.1) and handles one request at a time; it has no HTTPS, and sign-ins last until the server stops. Tablets on a restaurant network would need a hosted server with TLS. "Real time" here means every screen reads the shared database, and the table board refreshes every 3 seconds. Response time was measured on one machine, not over a network.
- **The readability target (90% of non-financial users) needs a real usability test.** The automated test only checks for a plain-language net-position sentence and the absence of accounting terms.
- Correcting a payment after its day is closed changes the reports but not the closed reconciliation. A real deployment should reopen that day for review.
- Sales tax, discounts, voids, refunds and cash tips paid out from the drawer are out of scope.

### Known weak points

A security review found these. The first three are fixed and covered by `tests/test_hardening.py`. The rest are known, and a real deployment would need to deal with them.

| Weak point | Status |
|---|---|
| No limit on wrong PINs | Fixed: 5 wrong PINs lock the account for 15 minutes |
| A count made after midnight went to the next day and raised a false "over" escalation | Fixed: the business day runs until 4 a.m. |
| A form's "go back" link could send staff to another site | Fixed: only paths on this site are followed |
| Anyone with the database file can drop the triggers and change payments, approvals or the audit log | Known. The triggers stop accidents, not a determined insider with the file. A real system would use a database server that gives the application no right to alter its triggers, or a hash-chained audit log that an outside copy can check |
| The demo and prototype accounts use PINs printed in this README, and there is no screen to add staff or change PINs | Known. For demonstration only |
| Sign-ins never expire, there is no HTTPS, and the server handles one request at a time | Known (see Single register, above) |
| A correction after a day is closed does not reopen that day | Known (see above) |
| `--pin` on the command line is saved in shell history | Known. Leave `--pin` out and the CLI asks for it without echoing |
