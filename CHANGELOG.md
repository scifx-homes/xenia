# Changelog

## 1.0.4 — Xenia can be translated

Nothing to do on your side. In English, Xenia looks and works as before.

- **Xenia can be translated.** Every word of the panel, the "Shared with me" dashboard and the phone page (what a guest sees, with its notifications, live view and spoken messages) is now in a language file, so Xenia can speak another language without changing its code.
- **Which language.** The panel and the dashboard follow the language of your Home Assistant profile; the phone page follows the guest's browser. `de-AT` uses an Austrian German file if there is one, otherwise German.
- **Anything not translated shows in English,** so a translation can start small and grow.
- **Dates and times** on the panel and the dashboard follow your profile's language too; on the phone page they follow the guest's browser.
- **Setting Xenia up** (Settings → Devices & services: setup, Configure, Repairs, the connection and visitor sensors) is translated the way Home Assistant translates every integration.
- **Not translatable yet:** sentences the home's server writes and the panel or page shows as they come: the lines in Activity, error messages and the reasons a home or a phone was refused. Also the names of Xenia's devices and anything Home Assistant shows beyond what it translates itself. These stay in English for now.
- **How to add a language:** [docs/TRANSLATING.md](docs/TRANSLATING.md). Translators are credited here, in the release that brings their language.
- **Home Assistant stays responsive when a guest opens a Wi-Fi network.** The QR code a phone camera reads to join is now drawn in the background, not on Home Assistant's main loop (from the HACS Marketplace review).

## 1.0.3 — the Home Assistant review

Changes asked for in the review of Xenia for the HACS Marketplace. Nothing to do on your side.

- **Talking back through Reolink's own connection is removed.** Xenia used the connection the Reolink integration had logged in with, to talk to Reolink cameras, also behind a Reolink NVR. An integration should not reach into another one, so that way is gone. Talking back now works wherever Home Assistant's own two-way audio works for that camera, Reolink included. Where it doesn't, the page shows no **Talk** button and says "Talking back isn't available for this camera." Watching, the doorbell and the visitor sensors work as before. **Reolink cameras behind a Reolink NVR can no longer talk back:** Home Assistant may list two-way audio for them, but its own talk cannot reach a camera behind an NVR, so Xenia offers no Talk there rather than a button that does nothing. A Reolink camera connected on its own talks wherever Home Assistant's two-way audio works.
- **"Show HACS cards" is gone.** The owner's *Let other homes use HACS cards from this view* and the receiving home's *Show HACS cards from this home* are removed. A dashboard view received from another home always uses Home Assistant's own cards, showing the same devices. Some HACS cards run code written in their settings, so they no longer travel between homes at all. Shares and connections that had the option on keep working, as if it were off.
- **The sign-in code is a password field.** In Settings → Devices & services → Xenia → Configure → Connect to a share, the code is now hidden as you type it.
- **Home Assistant stays responsive.** Work that could hold up Home Assistant now runs in the background: checking a spoken message's sound file, loading the audio library at start, making or reading the notification key, and encrypting each notification for each phone.
- **The code is hidden in the panel too:** the *Code* box under Received → Connect a share now hides what you type.
- **No stray "null" on received shares.** A connected share in Received showed the word "null" next to *Disconnect*. Fixed.
- **Clearer camera wording.** When you choose *Watch and talk*, the panel now says talking works where the camera has Home Assistant's two-way audio.

## 1.0.2 — from the first users

### Every way to share, switch and renew a link

The heart of this release. A share and its link are now separate: switch a share on and off, renew it or change its link without rebuilding it. A link that stopped working never comes back by itself. Full page: [docs/SHARE-OPTIONS.md](docs/SHARE-OPTIONS.md).

| Situation | Option | The link |
|---|---|---|
| Its end passed | **Extend** | The same link works again |
| Its opens were used up | **Add opens** | The same link works again |
| You turned it off | **Turn on with a new link** (main button) | A new link, same share, settings and history |
| You turned it off | **Turn on again (same link)…** (asks first) | The old link works again |
| Off, ended or used up | **Share again** | A separate new share and link |
| On and running | **New link…** (asks first) | A new link now; the old one is shut out |
| Any share | **When turned back on:** new link (recommended) or same link | Sets the main button |
| Any share | **A switch for this share** (opt-in) | On always means a new link |
| Starting fresh | **Ready-made shares** | A new share from a saved setup |

### All changes

- **Can people reach you?** Xenia checks the address its links carry, from your own home: not set, a home network address, plain http, https without a certificate or with one phones won't trust or made for another name. Each answer is one plain sentence, in the panel's header, as a warning before a link is handed out, and as a Repairs issue ("Xenia: share links can't open from outside") while links can't open. No outside service is asked.
- **Last opened from outside** on each share: when a phone or another home last opened it from outside your home network, and whether over https.
- **Bring an ended share back.** **Extend** a share that reached its end, or **Add opens** to one that was used up: the same link works again, people keep their codes, and a home on the link connects again by itself. **Share again** makes a new share with the same settings and a **new link**; the old link never works again. **Turn on again** (with a warning) makes the old link work again, and is remembered through a backup restore.
- **A new link for the same share** (GitHub issue #3). **Turn on with a new link** is now the main button on a share you turned off: the same share, card, settings, people and history, under a new link; the old link never works again. **New link…** replaces the link of a share that is on, after asking ("Anyone using the old link will be shut out"). Each share chooses **when it is turned back on: a new link (recommended) or the same link**. People keep their codes and sign in again; a home on the old link is told plainly and doesn't keep trying. Live views and notifications started on the old link end with it.
- **A switch per share, if you want one** ("Show a switch for this share", off by default): **Guest room share** for a dashboard or an automation. On always means a new link, shown only in the Xenia panel and, if you pick one, sent to your phone's notify service; off turns the share off. Anyone who can see the switch can flip it, so it is opt-in per share.
- **Restores never bring back an older link:** every new link is written to the restore journal; a share whose link was replaced after a backup gets another new one, and Repairs lists them.
- **The address in the link, per share:** automatic, the outside address, the home network only (a guest staying in the house), or your own https address.
- **Ready-made shares.** **Save as ready-made** on any share (Guest room, Babysitter tonight, Neighbour while away). Next time: pick it, type a name, Share. It keeps what is shared and how, never people, codes or the link.
- A connection in another home whose share ended tries again by itself, less and less often, and has **Try again** under Received.
- **No more "[object Object]" in the panel** (GitHub discussion #4, reported by @mrhr95, diagnosed by @Shiva-Chunbuk). When the Home Assistant app on a phone comes back from the background, its connection is briefly gone; the panel's red banner then showed "[object Object]". Every error now reads as words and says what failed ("Could not load your shares: Lost the connection to Home Assistant."), the banner goes by itself once the connection is back, and what failed is written to the Home Assistant log when debug logging is on for Xenia.

## 1.0.1

- **Activity no longer shows a false refusal** when a device asks for the person's code again. Being asked for the code is the normal first step; only a wrong code is listed as refused, and the line now says "a wrong code was typed".
- **Actions now say what was asked**, for example "Sam asked to unlock Front door lock". Home Assistant accepting a command does not mean the device did it; some cloud locks accept and stay locked.
- **The phone page waits for the device.** After a lock, door, garage, valve or alarm action it says "Sent — waiting for …" until the device reports the new state, and tells you calmly if it has not reported back within 30 seconds.
- **Alarm panel buttons fit on a phone.** On a narrow screen the alarm's Home, Away, Night and Disarm buttons ran past the card's right edge; they now wrap onto a second line. The same fix covers locks with Open, covers, media players, vacuums and mowers.
- **Security reports:** SECURITY.md asks you to reproduce the problem yourself and, where you can, include a proposed fix.
- **Contributing:** CONTRIBUTING.md (bugs, ideas, security, how to send a change, Apache-2.0 with DCO sign-off, AI-assisted contributions), a Code of Conduct (Contributor Covenant 2.1) and a pull request template. Pull requests are checked for a `Signed-off-by` line.

## 1.0.0 — first release

- **Share parts of your home** with people and with other homes: pick devices, or a whole dashboard view with its layout, each one see-only or with control, for a few hours, a night, a week or with no end.
- **One link, two ways to open it.** On a phone it is a simple live page with only the shared devices, no app and no account. Pasted into another Home Assistant with Xenia, the devices arrive there as its own entities, for its dashboards, voice and automations: lights, locks, thermostats, covers, alarm panels (with their codes), media players and scenes as the same kind of device, and a shared doorbell rings there too.
- **Sign-in codes per person**, if you want them, with times per person (weekdays 12:00 to 13:00, say). Remove a person or turn a share off and it stops on the next request, open pages included.
- **Limits per device:** a range (a thermostat between 19 and 23), the person's code asked again for a lock or an alarm, control only while another device is in a state, presence as home / away / a zone, hourly summaries instead of live readings, a Wi-Fi network with its join code.
- **Intercom:** a camera can be shared live, or live with talking back through its speaker (sign-in with codes needed to talk); Reolink doorbells and cameras, also behind an NVR, talk over the Reolink integration's own connection. A doorbell press tells every open page that may watch that door. When a shared Reolink camera's Record audio is off (which also mutes its microphone in the live view), a repair says so and turns it on.
- **Notifications** on the phone, even with the page closed: the doorbell, your own alerts about devices in the share, and "your access ends in 1 hour". Tapping one never uses up an open.
- **Speak to the house:** someone you share a speaker with can send a typed or recorded message, spoken on the speakers and voice assistants the share allows, after their name (Alexa speakers take typed messages only).
- **Public links** for posting anywhere: see-only, no sign-in, with limits on updates, watchers and requests filled in.
- **History** of the shared devices for another home, only inside the period you allow.
- **Activity:** every open, sign-in, action and refusal is in your home's history, with names; locks, doors and alarms used through a share also send you an alert, through Home Assistant's notifications or your own alert script.
- **The Activity tab:** the whole home's history in plain sentences, by day, with filters, search, a **Verified** check of the hash-chained history (or exactly where it breaks), **Needs attention** for the last 7 days, **Export CSV**, and **Keep activity for** 3 to 24 months or forever.
- **Homes prove who they are.** Every share is signed with your home's own key. A receiving home checks your key on every connection, proves its own, and never sends the link's secret over the wire; the first home to connect is pinned to the share.
- **Two owners of one device:** a share that gives one named home full control, where both homes see each other's use.
- **Shared with me:** a dashboard in the receiving home, laid out the way the other home laid out its view, built from Home Assistant's own cards. HACS cards only when both homes agree.
- **When the other home is offline,** its devices show unknown, never an old state, and pressing one says so at once.
- **Recovery kit and backups:** a passphrase-encrypted kit lets a new box take over a lost home's name and links; restoring an older backup does not bring back shares you turned off since.
- **Your home in an open format:** Xenia keeps a `.scifx` description of the home, its shares and its history in your config folder, and **Export my home** gives you all of it as one file.
- **Who is visiting:** in the sharing home, a sensor per person of a share (`sensor.porch_dad`): away, on the page, watching or talking, with the camera and its name; one Visitors sensor for a share without codes. `xenia_access` fires `talk` each time someone starts talking.
- **Events and blueprints** for automations: `xenia_access`, `xenia_link_status`, `xenia_link_unreachable`, and three ready-made blueprints.
