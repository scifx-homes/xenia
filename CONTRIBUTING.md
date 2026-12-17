# Contributing to Xenia

Thanks for helping. Xenia decides who can see and control devices in someone's home, so
changes are reviewed carefully and kept small.

By taking part you agree to follow the [Code of Conduct](CODE_OF_CONDUCT.md).

## Bugs, ideas and questions

- **A bug:** open an [Issue](https://github.com/scifx-homes/xenia/issues/new/choose) with the
  *Something doesn't work* form. Say what you did, what you expected and what happened, with
  the Xenia and Home Assistant versions. Remove share links, codes and your home's address from
  logs and screenshots first: a Xenia link is a key.
- **An idea:** use the idea form in Issues, or start a thread in
  [Discussions](https://github.com/scifx-homes/xenia/discussions).
- **A question, or how to do something:** ask in
  [Discussions](https://github.com/scifx-homes/xenia/discussions).
- **A security problem:** never in a public issue. Report it privately, as
  [SECURITY.md](SECURITY.md) explains (the *Report a vulnerability* button on the Security tab,
  or email). Please reproduce it yourself first.

## Sending a change

1. **Fork** the repository and make a branch for one change.
2. **Keep it small and focused.** One fix or one feature per pull request. For anything large,
   or anything that changes who can see or do what, open a Discussion or an Issue first so we
   can agree on the approach before you spend time on it.
3. **Run the offline checks.** They need Python with `homeassistant`, `cryptography` and
   `jsonschema` installed, but no running Home Assistant:

   ```
   python tools/check_components.py
   python tools/check_grant.py
   python tools/check_view.py
   python tools/check_controls.py
   python tools/check_activity.py
   python tools/check_intercom.py
   python tools/check_push.py
   python tools/check_announce.py
   python tools/check_visitors.py
   node --check custom_components/xenia/www/share.js
   ```

   Add or update a check for what you changed. The end-to-end suites (`tools/e2e_*.py`) run
   against test Home Assistant instances; say in the pull request if you ran them.
4. **Update the docs** (`README.md`, `docs/`) when behaviour or wording changes, and add a line
   to `CHANGELOG.md`.
5. **Sign off every commit** (see below) and open the pull request. The template asks what
   changed, why, and how you tested it.

## Review

- A maintainer reviews every pull request. Expect questions, and possibly a request to split
  or narrow the change.
- Changes to access rules (`grant.py`), the dashboard filter (`view.py`), sign-in, links between
  homes or anything else in [docs/PROTECTION.md](docs/PROTECTION.md) get the closest review and
  need a check that shows the protection still holds.
- CI must pass. We may close pull requests that go quiet for a long time; you can reopen them.

## Licence and sign-off (DCO)

Xenia is licensed under the [Apache License 2.0](LICENSE). Contributions are accepted under the
same licence (inbound = outbound): by sending a contribution you license it under Apache-2.0.

Every commit must carry a `Signed-off-by` line with your real name and email, certifying the
[Developer Certificate of Origin 1.1](https://developercertificate.org/). Add it with
`git commit -s`:

```
Signed-off-by: Your Name <you@example.com>
```

A check on each pull request looks for it. To add it to commits you already made:
`git rebase --signoff main`, then push again.

The text you certify:

```
Developer Certificate of Origin
Version 1.1

Copyright (C) 2004, 2006 The Linux Foundation and its contributors.

Everyone is permitted to copy and distribute verbatim copies of this
license document, but changing it is not allowed.


Developer's Certificate of Origin 1.1

By making a contribution to this project, I certify that:

(a) The contribution was created in whole or in part by me and I
    have the right to submit it under the open source license
    indicated in the file; or

(b) The contribution is based upon previous work that, to the best
    of my knowledge, is covered under an appropriate open source
    license and I have the right under that license to submit that
    work with modifications, whether created in whole or in part
    by me, under the same open source license (unless I am
    permitted to submit under a different license), as indicated
    in the file; or

(c) The contribution was provided directly to me by some other
    person who certified (a), (b) or (c) and I have not modified
    it.

(d) I understand and agree that this project and the contribution
    are public and that a record of the contribution (including all
    personal information I submit with it, including my sign-off) is
    maintained indefinitely and may be redistributed consistent with
    this project or the open source license(s) involved.
```

## AI-assisted contributions

Using AI tools is fine. What matters is that you stand behind what you send:

- **Understand it and test it.** You must be able to explain every line of the change and how
  you checked it. "The tool wrote it" is not a review.
- **Say so.** Tick *AI-assisted* in the pull request template and say briefly what the tool did.
- **No bulk or unverified pull requests or reports.** Mass-generated changes, drive-by
  refactors and reports nobody has reproduced will be closed.
- **Security reports must be reproduced** by you before you send them (see
  [SECURITY.md](SECURITY.md)).
- Your sign-off covers AI-assisted work too: you certify the DCO for all of it.
