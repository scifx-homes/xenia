# Changelog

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
