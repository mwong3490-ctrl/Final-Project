# Requirements traceability

This matrix follows each requirement from the *Cash Management Program, Assignment 2* report through the design to the evidence:

**workflow step → requirement and validation question → architecture component / control point → code → test → observed result**

The validation questions and expected evidence are the ones in the report. Component names match the [reference architecture](architecture.png). To run every check:

```
python -m unittest discover -s tests -t tests      # 85 tests, all pass
```

## Functional requirements

| ID | Requirement · validation question (report) | Workflow step · component | Code | Test | Observed result | Status |
|----|----|----|----|----|----|----|
| REQ-01 | Accept cash, card, check and e-pay at bill presentation. *Can a server or receptionist log a payment of each type without error?* | 6 · Payment capture | `payments.PaymentService.record_payment` | `test_payments.REQ01AcceptsAllPaymentTypes` | 4 of 4 types saved with the right amount, method and timestamp; a receptionist can also log one | Met |
| REQ-02 | Keep a digital record of every receipt. *Is a retrievable record created even if the paper receipt is lost?* | 6 · Digital receipt store | `payments.find_receipts`; `receipts` table cannot be changed (db triggers) | `test_payments.REQ02DigitalReceipts` | 50 of 50 receipts found by date, table and amount; edits and deletes are refused | Met |
| REQ-03 | Flag entry problems at input, not only at reconciliation. *Is an incomplete or mismatched entry flagged right away?* | 6–7 · CP2 Validation | `payments.PaymentService.validate` | `test_payments.REQ03ValidationAtPointOfInput` | Missing method, unbilled check and already-paid check are blocked; wrong total and duplicate warn; in every case nothing is saved until the warning is acknowledged | Met |
| REQ-04 | Daily reconciliation summary, expected vs recorded. *Does the summary total both sides and show any variance?* | End of day · Reconciliation engine | `reconciliation.ReconciliationService.run` | `test_reconciliation.REQ04DailySummary` | The deliberate $20 shortage is flagged with both sides shown | Met |
| REQ-05 | Send discrepancies to an escalation queue that the receptionist and owner can see; never resolve them automatically. *Does a flagged gap need a person's sign-off?* | End of day · Escalation queue | `reconciliation.queue`, `resolve` | `test_reconciliation.REQ05EscalationQueue` | The receptionist and manager both see the queue; the day stays Escalated after the numbers are fixed, until a named manager resolves it | Met |
| REQ-06 | Real-time table status for the receptionist. *Does the receptionist see current status without checking the floor?* | 1, 7 · Table and waitlist | `floor.FloorService.board`, `set_status` | `test_floor.REQ06TableStatus` | A server's change is on the receptionist's board on the next read (report target: under 30 s) | Met |
| REQ-07 | Timestamped receptionist-to-server handoff. *Can every party be traced to who seated them and who served them?* | 1 · Table and waitlist | `floor.FloorService.seat_party`, `handoffs` | `test_floor.REQ07Handoff` | 20 of 20 parties have a timestamp, table, receptionist and server | Met |
| REQ-08 | Owner cash-flow report with no manual recalculation. *Can the owner see the net cash position without a separate count?* | Owner's report · Reports and dashboard | `reports.ReportService.cash_flow` | `test_reports.REQ08CashFlowReport` | 7-day report matches an independent tally exactly ($0.00 gap; target ±$5) | Met |
| REQ-09 | A person is the final approver of every correction. *Is there any path that corrects a record without a person confirming it?* | Corrections · CP4 Named approval | `corrections.CorrectionService`; `transactions_require_approved_correction` trigger | `test_corrections.REQ09HumanIsFinalApprover` | A direct database edit, self-approval and approval by a server or receptionist are all blocked; a request alone changes nothing | Met |
| REQ-10 | Audit trail of every edit. *Can every edit be traced to a user and a time?* | Corrections · Audit log | `Context.audit`; `audit_log` cannot be changed (db triggers) | `test_corrections.REQ10AuditTrail` | The entry shows prior value, new value, editor and time; the log and version history cannot be altered | Met |

## Nonfunctional requirements

The first version of the report labeled these REQ-01–08; the revised report uses NFR-01–08, as here.

| ID | Category · measure (report) | Component | Code | Test | Observed result | Status |
|----|----|----|----|----|----|----|
| NFR-01 | Privacy: 100% of unauthorized attempts blocked and logged | CP1 Access control | `access.ROLE_PERMISSIONS`, `AccessControl.require` / `deny` | `test_access.NFR01RoleBasedAccess` | 12 of 12 attempts blocked and logged; servers see only their own payments; guest contact details are hidden from servers | Met |
| NFR-02 | Security: data encrypted at rest (AES-256) and in transit (TLS 1.2+) | Transaction database | PINs stored as salted PBKDF2 hashes only | `test_access.SignIn.test_pins_are_stored_as_salted_hashes` | Encryption at rest and TLS are **not** in the prototype | Partly met |
| NFR-03 | Source traceability: 100% of 50 transactions tagged with channel and entering staff | Transaction database | `seatings.channel` is copied to each transaction, along with `entered_by` | `test_payments.NFR03SourceTraceability` | 50 of 50 tagged | Met |
| NFR-04 | Review status: no status change without a logged, named user | Escalation queue | `ReviewStatus`; `ReconciliationService._transition` | `test_reconciliation.NFR04ReviewStatusIsLogged` | Every Pending / Reviewed / Escalated / Resolved change has an audit entry naming the user | Met |
| NFR-05 | Readability: 90% of non-financial users state the cash position unaided | Reports and dashboard | `reports._summarize` | `test_reports.NFR05PlainLanguage` | The summary states the cash position with no accounting terms; the user test has not been run | Partly met |
| NFR-06 | Response time: under 5 s in at least 95% of a 50-transaction peak | All (shared database) | Single shared database, no caching layer | `test_performance.NFR06ResponseTime` | 50 of 50 under 5 s; slowest about 1 ms (in-memory database, one machine) | Met |
| NFR-07 | AI advisory only: zero record changes from AI alone across 100 transactions | AI advisory service, CP5 | `advisory.AdvisoryService`; `explainer.ClaudeExplainer` | `test_advisory.NFR07AdvisoryOnly`, `test_explainer.NFR07ExplanationIsAdviceOnly` | Analysing and accepting advice change zero records; every suggestion shows its confidence; only the CP4 approval changes the payment. Claude's explanations (tested with a fake model) change no record, are dropped if they add a number, and fall back to the rule's text on any failure | Met |
| NFR-08 | Retained human authority: a named approver on 100% of finalized corrections | CP4 Named approval | `corrections.approve`, `reconciliation.resolve` | `test_corrections.NFR08NamedApproverOnEveryCorrection` | Every finalized correction names a second person as approver | Met |

## Control points

| Control point | Requirements it enforces | Where it is enforced |
|----|----|----|
| CP1 Access control | NFR-01 | `access.AccessControl.require`, called at the start of every service method; `AccessControl.login` locks an account after 5 wrong PINs (`test_hardening.PinLockout`) |
| CP2 Validation | REQ-03 | `payments.PaymentService.validate`, which runs before every save |
| CP3 Human review | REQ-04, NFR-04 | `reconciliation.review`: a balanced day stays Pending until a manager reviews it; a gap over $1.00 escalates it |
| CP4 Named approval | REQ-05, REQ-09, NFR-08 | `corrections.approve` (must be a second person) and `reconciliation.resolve` (needs a written note) |
| CP5 Accept or reject AI | NFR-07 | `advisory.decide`: accepting only opens a correction request, which still goes through CP4 |
