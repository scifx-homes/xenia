<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/banner-dark.png">
    <img alt="Xenia: share parts of your Home Assistant with other homes and people. Home to home, no cloud in the middle." src="docs/images/banner-light.png" width="800">
  </picture>
</p>

<p align="center">
  <a href="https://github.com/scifx-homes/xenia/releases"><img alt="Release" src="https://img.shields.io/github/v/release/scifx-homes/xenia?include_prereleases&label=release"></a>
  <img alt="Home Assistant 2026.12.2 or later" src="https://img.shields.io/badge/Home%20Assistant-2026.12.2%2B-41BDF5">
  <a href="https://github.com/scifx-homes/xenia/actions/workflows/validate.yml"><img alt="Checks" src="https://github.com/scifx-homes/xenia/actions/workflows/validate.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="Licence: Apache-2.0" src="https://img.shields.io/badge/licence-Apache--2.0-5443C4"></a>
</p>

**Xenia** lets you share parts of your Home Assistant: a porch light with the neighbours, the front door with a dog sitter for one night, a sensor with family in another town. You choose the devices, whether each one is see-only or can be controlled, and for how long. One link works on a phone and in another Home Assistant. Nothing sits in the middle: no account, no Xenia cloud, no server of ours.

*Xenia* (ZEE-nee-a) is the old Greek word for the bond between a host and a guest. Not related to Xenia espresso machines or the Xenia emulator.

> **First public release (1.0.1).** Every change runs through hundreds of automated end-to-end checks on linked test homes. Questions and ideas are welcome in [Discussions](https://github.com/scifx-homes/xenia/discussions), bugs in [Issues](https://github.com/scifx-homes/xenia/issues).

[Watch what Xenia is for (3:54)](https://scifx.homes/xenia/) · [all the videos](https://scifx.homes/xenia/#watch) · [How to use it](docs/GUIDE.md) · [Every way to share](docs/SHARE-OPTIONS.md) · [What it protects](docs/PROTECTION.md)

## What it does

<table>
<tr>
<td width="50%" valign="top">

**Share with another home.** Paste the link into the other home's Xenia. Your devices show up there as its own entities, so they work in its dashboards, voice and automations: *"when Mom's front door opens at night, turn on our hallway light."* Lights, locks, thermostats, covers, alarm panels, media players and scenes arrive as the same kind of device, and a shared doorbell rings there too.

<img src="docs/images/received.png" alt="Another Home Assistant showing a porch light and a lamp it received from My Home, with who shared them and what it may control">

</td>
<td width="50%" valign="top">

**Send a link to a phone.** It opens as a simple live page with only the devices you chose. No app, no account. Ask for a code if you like, and choose how long it lasts.

<p align="center"><img src="docs/images/phone.png" alt="A phone page called Dog sitter, from My Home: front door with lock and unlock, porch light switch, garage door see-only" width="300"></p>

</td>
</tr>
<tr>
<td width="50%" valign="top">

**Choose exactly what.** Pick devices, or a whole dashboard view with its layout. Each device is see-only or can control, with optional limits (a thermostat between 19 and 23, a lock that asks for the code again).

<img src="docs/images/new-share.png" alt="Xenia's New share form: lights ticked, each set to See only or Can control">

</td>
<td width="50%" valign="top">

**See and stop it.** Every open, action and refusal is in the activity, with names. Edit a share and everyone using it updates at once; turn it off and it stops on the next request.

<img src="docs/images/shared-by-me.png" alt="Xenia's Shared by me page: the share For the cabin, what it covers, who uses it, and its activity">

</td>
</tr>
</table>

<table>
<tr>
<td width="50%" valign="top">

**At the door.** Share a camera live, or live with talking back through its speaker (talking needs sign-in codes). Talking back works wherever Home Assistant's own two-way audio works for that camera, Reolink cameras connected on their own included (not cameras behind a Reolink NVR); where it doesn't, the page simply offers no Talk. A doorbell press rings every open page that may watch that door. In your home, a sensor per person says who is on the page, watching or talking: *"when Dad is watching the porch, turn the porch light violet."*

</td>
<td width="50%" valign="top">

**Notifications.** The phone page can ring when someone is at the door, send the alerts you chose about the shared devices, and say "your access ends in 1 hour", even with the page closed. On an iPhone, add the page to the Home Screen first.

</td>
</tr>
<tr>
<td width="50%" valign="top">

**Speak to the house.** Someone you share a speaker with can type or record a message; it is spoken on the speakers the share allows, after their name. Alexa speakers take typed messages only.

</td>
<td width="50%" valign="top">

**The Activity tab.** Your home's whole history in plain sentences, by day, with filters, a **Verified** check of its chain, **Export CSV**, and how long to keep it.

</td>
</tr>
</table>

If the other home goes offline, its devices show **unknown**, never an old state, and pressing one says so instead of quietly doing nothing.

## Install

Home Assistant 2026.12.2 or later. If yours is older, update Home Assistant first.

[![Open your Home Assistant instance and open this repository in HACS.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=scifx-homes&repository=xenia&category=integration)
[![Open your Home Assistant instance and start setting up Xenia.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=xenia)

1. **Download Xenia.** In the **Marketplace**, add `https://github.com/scifx-homes/xenia` as a custom repository of type **Integration**, then download **Xenia**. The first time you add a custom repository, the Marketplace asks you to connect it to GitHub once; it only reads public information. A listing in the Marketplace is on its way. Or copy `custom_components/xenia` from the [latest release](https://github.com/scifx-homes/xenia/releases) into your `config/custom_components/`.
2. **Restart** Home Assistant.
3. **Settings → Devices & services → Add integration → Xenia.** One entry does both sharing and receiving. **Xenia** appears in the sidebar for admins.

For links to work away from home, your Home Assistant must already be reachable from outside, through Home Assistant Link (formerly Home Assistant Cloud), a tunnel or a reverse proxy, with an **external URL** set (Settings → System → Network). Use https: talking back, notifications and recorded messages need it. Xenia adds no server of its own; it answers through Home Assistant's web server. The Xenia panel checks that address for you (**Can people reach you?**, at the top) and says in one sentence what is wrong, if anything: see [Make your links work from outside](docs/GUIDE.md#make-your-links-work-from-outside).

## Quick start

**Share:** sidebar → **Xenia → New share** → name it → pick devices (see only or can control) → choose how long → **Create** → copy the link, show the QR, or send it from your phone. **Save as ready-made** on a share you will make again (a guest room, a babysitter), and next time it is: pick it, type a name, **Share**.

**Receive in another Home Assistant:** sidebar → **Xenia → Received** → paste the link (and the code, if the share asks for one). **Add a dashboard for it** gives you a "Shared with me" page laid out the way the other home laid it out.

Every step and setting, including sign-in codes, public links, time windows, limits, history and the events for automations, is in the [guide](docs/GUIDE.md).

## What it protects

- **You choose each device**, and whether it can be controlled. Every request is checked against the share, signed with your home's own key; only a fixed list of actions per device type is possible.
- **Sign-in codes per person** when you want them. Removing a person, turning a share off or reaching its end stops it at once, including open pages.
- **The link's secret never reaches a server log**: it stays in the part of the link browsers don't send, and another home never sends it at all. Wrong codes are limited per share and per address, and you are told when someone keeps guessing.
- **Everything is in your home's activity**, and Home Assistant's Logbook shows who used a lock or door.

**What it does not cover:** Xenia guards only the links it makes. Anyone with a Home Assistant login, the Home Assistant app or a long-lived token on your home can still reach every device, whatever your shares say. Give people a Xenia link instead of a login. The full list, including what is not built yet, is in [PROTECTION.md](docs/PROTECTION.md).

## Xenia and Remote Home Assistant

[Remote Home Assistant](https://github.com/custom-components/remote_homeassistant) mirrors a whole other instance into yours, using a long-lived token on that instance. Xenia shares only what the owner picked:

| | Remote Home Assistant | Xenia |
|---|---|---|
| What the other side gets | everything the token's user sees | only the devices in the share, see-only or control, per device |
| Ends | when someone deletes the token | when the share ends, or the owner turns it off; at once |
| Proof | none | every share is signed by the home that gave it; every use is in its history |
| Phones and guests | no | the same link opens a live page, no app or account |
| Both ways | set up twice | each home shares with the other, on its own terms |

Use Remote Home Assistant to run two of your own instances as one. Use Xenia between homes that each keep their own owner.

## Your home, in an open format

Xenia keeps a description of your home in the open [`.scifx`](https://scifx.com) format, in your config folder: an identity for the home and every device, every share as a signed permission, and a history where each line is chained to the one before. **Xenia → Shared by me → This home** (at the bottom) **→ Export my home** gives you all of it as one file. It is yours, and nothing in it depends on us.

## Questions

<details>
<summary><b>Is there a cloud or an account?</b></summary>

No. Homes and phones talk to your Home Assistant directly, through the way you already reach it from outside. Xenia sends nothing anywhere else and collects no usage data.
</details>

<details>
<summary><b>Does the other side need Xenia?</b></summary>

A phone needs nothing but a browser. Another Home Assistant needs Xenia to receive a share as its own devices.
</details>

## Develop and test

```
python tools/check_grant.py          # the access rules, no Home Assistant needed
python tools/check_view.py           # cutting a dashboard view down to a share
python tools/check_intercom.py       # live view and talking back, no Home Assistant needed
python tools/check_push.py           # notifications, no Home Assistant needed
python tools/check_announce.py       # speaking to the house, no Home Assistant needed
python tools/check_activity.py       # the Activity tab, no Home Assistant needed
python tools/check_visitors.py       # the person sensors, no Home Assistant needed
python tools/check_reach.py          # "Can people reach you?" against stand-in homes on 127.0.0.1
python tools/check_errors.py         # error text in the panel is always words (needs node), no Home Assistant needed
python tools/check_i18n.py           # 68 checks: the words are all in www/i18n/en.json, languages match it (needs node)
python tools/mutate_i18n.py          # 31 mutants: each of those checks can fail
python tools/e2e_bring_back.py --restart  # 154 checks: extend, share again, new links, link address, ready-made
python tools/e2e_xenia.py --restart  # 381 checks on two real Home Assistants
python tools/e2e_two_house.py --restart  # 86 checks: two homes over a cable the test can cut
python tools/e2e_intercom.py <url> <config>     # 62 checks: a test camera, live and talking
python tools/e2e_intercom_page.py <url> <config> <out>  # 49 checks: the same on the phone page
python tools/e2e_push.py <url> <config>         # 78 checks: notifications, end to end
python tools/e2e_push_page.py <url> <config> <out>      # 48 checks: the page and its service worker
python tools/e2e_announce.py <url> <config>     # 87 checks: messages on test speakers
python tools/e2e_announce_page.py <url> <config> <out>  # 52 checks: the same on the phone page
python tools/e2e_visitors.py <url> <config>     # 34 checks: the person sensors on a test camera
python tools/check_scifx.py <config>  # a home's .scifx against the format's definitions
```

These suites run on every change. To send a change, see [CONTRIBUTING.md](CONTRIBUTING.md); to translate Xenia, see [docs/TRANSLATING.md](docs/TRANSLATING.md); to report a security problem privately, see [SECURITY.md](SECURITY.md).

## Licence

Apache-2.0. See [LICENSE](LICENSE). Xenia is made by SciFX Homes Inc.
