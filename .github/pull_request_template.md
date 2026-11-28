This repository is a fork built on TubeArchivist v0.6.0. Changes that belong in
TubeArchivist itself go to the upstream project; a pull request here is judged against this
fork's behaviour, not upstream's.

**Target branch:** `upgrade/v0.6.0`.

Please describe, in the body:

- the defect or gap, and how you reproduced it;
- what you changed and why that is the smallest fix;
- which tests cover it.

The gate that has to be green before merge (see `.pre-commit-config.yaml`):

    black --check -l 88 backend
    isort --check-only --profile black -l 88 backend
    flake8 backend
    codespell --quiet-level=2 backend
    pytest backend

Frontend changes additionally need `npm run lint`, `npx tsc --noEmit` and `npm test` in
`frontend/`. A change that also reformats unrelated files will be asked to drop them.

---

## I'm a human

- [ ] I confirm that I'm a human opening this PR.
