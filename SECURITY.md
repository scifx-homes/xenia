# Security

Xenia decides who can see and control devices in someone's home, so security reports come first.

## Reporting a problem

Please report privately, in one of two ways:

- GitHub's **Report a vulnerability** button on this repository (Security tab);
- email to hello@scifx.homes.

Do not open a public issue for anything that could give access to a home.

Include the Xenia and Home Assistant versions, what you did, what you expected, and what happened. A small reproduction helps most.

Please reproduce the problem yourself before you report it and, where you can, include a proposed fix. Reports that are unverified output of automated or AI tools may be closed.

## What counts

Anything that lets a link holder, a linked home or a page do more than the share allows, for example:

- reaching a device that is not in the share;
- controlling a device that is shared see-only;
- reading history outside the shared period;
- getting past sign-in codes or lockouts;
- a share that still works after its end;
- a hostile linked home harming the home that receives its devices;
- running script in the phone page or the panel;
- learning a share's secret or a person's code.

## What does not count

- Anything that needs the owner's Home Assistant admin account. That account can already change every share.
- Problems in Home Assistant itself. Please report those to Home Assistant: https://www.home-assistant.io/security/

## What happens next

We acknowledge a report within 3 working days. We aim to fix it, or give you a plan, within 30 days.

## Supported versions

Only the latest release gets fixes.

## Disclosure

Please keep the problem private for 90 days or until a fix ships, whichever comes first. We credit you in the release notes if you want.

## How Xenia is built to be safe

[docs/PROTECTION.md](docs/PROTECTION.md) lists the protections and the known limits. The access logic (`grant.py`) and the dashboard filter (`view.py`) have no Home Assistant code in them, and their tests run on their own: `python tools/check_grant.py` and `python tools/check_view.py`.
