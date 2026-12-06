# Contributing

Thanks for your interest. This is a course prototype, so changes should keep it small and easy to check.

## Set up

1. Install Python 3.10 or newer. No other packages are needed.
2. Clone the repository and run the tests:

```
git clone https://github.com/mwong3490-ctrl/Final-Project.git
cd Final-Project
python -m unittest discover -s tests -t tests
```

## Making a change

- Open an issue first that says which requirement (REQ-xx or NFR-xx) or control point (CP1–CP5) the change affects.
- Keep each module matched to its component in the [reference architecture](docs/architecture.png).
- Add or update a test. Tests for a requirement go in the test class named after its ID.
- If a requirement's code, test or result changes, update [docs/TRACEABILITY.md](docs/TRACEABILITY.md) too.
- Never add a path that changes a payment, approval or audit entry without a named person approving it (CP4).
- Do not commit real customer, payment or staff data, or any `.db` file.

## Commit messages

Write one line that says what changed and why, for example `Block self-approval of corrections (REQ-09)`.

## Pull requests

All tests must pass. Describe what you changed, which requirements it affects, and how you checked it.
