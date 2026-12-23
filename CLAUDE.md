# Working on this repo

A Home Assistant app (add-on), `up_finance/`, that syncs Up Bank transactions into SQLite, publishes
sensors and serves a read-only data API. This repo is public.

## Never put real data in it

No real names, places, payees, PayID handles, account names, amounts, dates of real transactions
or health details in code, tests, docs, skills or commit messages. Test data is invented: people are
Alex and Sam, payees are made up (Acme Contracting, Riverside Dental, Hillside GP), amounts are round
or random. Data from a real sync stays in `.dev-data/` (ignored) and never goes into a fixture.

## Checks

```sh
cd up_finance && python3 -m unittest discover -s tests -v
```

## Releasing

Bump `version` in `up_finance/config.yaml`, add a line to `up_finance/CHANGELOG.md`, commit, push
`main`, then tag `v<version>` and push the tag.
