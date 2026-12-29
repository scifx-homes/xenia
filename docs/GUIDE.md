# Using Xenia

The [README](../README.md) is the short version. This page has every step and setting.

- [Share](#share)
- [Intercom](#intercom)
- [Notifications](#notifications)
- [Speak to the house](#speak-to-the-house)
- [Bring an ended share back](#bring-an-ended-share-back)
- [Ready-made shares](#ready-made-shares)
- [Make your links work from outside](#make-your-links-work-from-outside)
- [Receive (in another Home Assistant)](#receive-in-another-home-assistant)
- [Alerts and automations](#alerts-and-automations)
- [History](#history)
- [Your home, in an open format](#your-home-in-an-open-format)

What Xenia protects, and what it does not, is on its own page: [PROTECTION.md](PROTECTION.md).

## Share

**Sidebar → Xenia → New share**

1. **Name it.**
2. **What to share:** **Pick devices**, or choose **From a dashboard** to share a view with its cards and layout. For each device choose **See only** or **Can control**; a camera can also be **Watch live** or **Watch and talk**, a speaker **Can announce**. Search finds a device by its name, its room or its entity ID.
3. **How long:** 3 hours, Tonight, 24 hours, 7 days, or no end. Optionally limit how many times the link can be opened.
4. **Sign-in:** tick **Ask for a code** and add people by name. A code is made for each one, or type your own (6 to 32 characters; spaces and dashes don't count).
5. **Public link and load:** tick **Public link** to post it anywhere. Every device becomes see-only, sign-in is off, and safe limits are filled in (updates every 30 s, at most 50 watching, 20 requests a minute from one address, opens counted per hour). Any share can use these settings; a home-to-home link with a slow sensor can update every minute, for example.
6. **Create** → copy the link, show the QR, or send it with your phone's share sheet. Tell each person their code separately.

**Shared by me** lists every share with its newest activity: **Edit**, **Turn off**, **Remove**, and the people with their codes, how many devices each has signed in on, and **Remove person**. **See all in Activity** opens the Activity tab for that share.

**Activity** is the whole home's history in plain sentences, a day at a time: "Sam talked at Front door camera for 42 s", "Jordan announced on Kitchen speaker". Pick kinds (sign-ins, actions, refused and lockouts, live and talk, announcements, notifications, alerts, owner changes, links between homes), a share, a person, dates, or search; **Load older** goes further back; tap a line for all it holds. At the top: **Verified** when the history chain is whole (or exactly where it is not), **Needs attention** for the last 7 days (lockouts, repeated refusals, homes that failed to prove their key, key changes, alerts; dismiss what you have seen), and **Export CSV** of what the filter shows. **Keep activity for** 3, 6, 12 (default) or 24 months, or forever; the disk it takes is shown next to it. Every kind and its sentence is in [docs/EVENTS.md](EVENTS.md).

**Limits on a share** (set in the share form: **Limits** on each device, **When** on each person, **More options** for the rest):

| Setting | What it does |
|---------|--------------|
| **Limits** on a device | A range, such as temperature 19 to 23. Anything that would set it outside the range is refused: *open* and *close* count as fully open and closed, a light or fan turned on without a value comes on at the highest allowed, and a toggle back to the last value or a preset is refused. The holder's slider (or the other home's thermostat) stops at 19 and 23. |
| **Ask for their code again on every use** (under **Limits**) | Each action asks for the person's code again. Good for a lock or an alarm. Needs sign-in. |
| **When** on a person | Repeating times in your home's time zone, such as weekdays 12:00 to 13:00. Outside them that person is refused and told when it opens again. An open page closes when the time ends. |
| **Opens only on an event** (More options) | Control only while a device of yours is in a state. For example, the valve only while the leak sensor is on. |
| **Presence only** (More options) | People and trackers show as home, away or a named zone. No position, no time of change, no history. |
| **Summaries only** (More options) | Sensors show as hourly lowest, average and highest values. Never the live reading. No history. |
| **Add a Wi-Fi network** (More options) | The page shows the network name. It shows the password and a join QR only when asked. The password is never logged or written to `.scifx`. |

Cameras can be shared: the page shows a picture taken through the share, checked on every request; the camera's own token never leaves your home. A camera can also be shared live, with talking back: see [Intercom](#intercom). Speakers can take spoken messages: see [Speak to the house](#speak-to-the-house). On the phone page you can also use water heaters, vacuums, humidifiers, lawn mowers, alarm arm and disarm, media volume and track, and valve position. In another Home Assistant, water heaters, vacuums, humidifiers, lawn mowers and valves show as sensors; alarms and media players arrive as their own kind (below).

A lock or an alarm that asks for its own code asks for it on the phone page and in another Home Assistant too. The code goes to the device with that one action and is kept nowhere.

Doorbells and other event entities (a button that fires an event) can be shared, under **Doorbells and buttons**. The phone page shows the last press, "Rang at 14:02", with nothing to press.

Locks, garage doors, covers, valves and alarms send you a notification every time someone uses them through a share, with the person's name. Home Assistant's own **Logbook** shows it too, next to the device, with the person's name.

**The address in the link** (More options): **Automatic** (Home Assistant's outside address, or the home network one when there is none), **Outside address**, **Home network only** (the link opens only on your Wi-Fi: a guest staying in the house), or **My own https address** (a domain of yours that reaches this Home Assistant over https; **Check it** asks it from your home). The link and QR code change with it; the secret stays the same.

Each share shows when it was **last opened from outside** your home network, and whether over https. That is what really happened, so it is the best proof that links work.

## Intercom

A camera in a share can be shared three ways. Pick one when you add the camera:

- **See picture**: a still picture, taken when the page asks.
- **Watch live**: live video and the camera's sound.
- **Watch and talk**: live video, the camera's sound, and the phone's microphone through the
  camera's speaker. This needs sign-in with codes, so you always know who is talking, and you get
  a notification when someone starts talking.

On the phone page the camera shows **Live**. Live view shows the video with **Sound on**,
**Talk** (only with Watch and talk, and only when the camera has a speaker) and **Stop**. Talk is
a tap to start and a tap to stop. If live video does not start within 10 seconds, the page shows
the still picture again.

Talking needs the page to be opened on a secure (https) address, which is what Home Assistant
Link or any other remote access gives you. On a plain http address at home the page says
"Talking needs a secure (https) address"; watching still works.

**The doorbell.** When the doorbell on the same device as a shared camera is pressed, every open
page of a share that can watch that camera shows "Someone is at the door" with **Watch live**.
This works with a doorbell that Home Assistant shows as an event (device class doorbell), and
with the Visitor sensor of a Reolink doorbell. Phones with notifications on are told even when
the page is closed (see [Notifications](#notifications)).

**Limits.** A live view lasts at most 10 minutes; then the page offers **Keep watching**. At most
2 live views at once per share and 4 for the whole home, because each one uses your home's upload.
Live view stops when you turn the share off, change the camera back to See picture, remove the
person, or their hours end, and when the phone stops answering for 45 seconds.

**What you need.** Live video uses Home Assistant's own WebRTC for the camera: either go2rtc
(built into Home Assistant) or a camera integration with its own WebRTC. Away from home, the phone
reaches the camera through the relay your Home Assistant names for WebRTC (Home Assistant Link
includes one).

**Talking back** uses Home Assistant's own two-way audio, over WebRTC, for every camera,
Reolink included. Turn on the camera two-way audio preview in Home Assistant's Labs
(Settings > System > Labs); the camera integration has to offer it for that camera. Where
Home Assistant can't talk through a camera, the page shows no **Talk** button and says
"Talking back isn't available for this camera." Watching still works.

Until 1.0.2, Reolink cameras talked another way, through the Reolink integration's own
connection. That way is gone in 1.0.3: Xenia no longer reaches into another integration. A
Reolink camera behind a Reolink NVR shows no **Talk** button: Home Assistant can't talk to a
camera behind an NVR, even when it lists two-way audio for it. Watching, the doorbell and the
visitor sensors still work. A Reolink camera connected on its own talks wherever Home
Assistant's two-way audio works.

Talking stops when they tap Stop talking, and when the live view ends for any of the reasons above.

The activity of the share shows each live view: who, which camera, how long, why it ended, and
whether they talked. No video or sound is recorded.

**Troubleshooting: they see the door but hear nothing.** On Reolink cameras and doorbells, the
**Record audio** switch of the Reolink integration also turns the camera's microphone off in the
live view. When a Reolink camera with two-way audio is in a share and its Record audio is off,
Xenia opens a repair in Settings > System > Repairs: "Turn on Record audio on ‹camera›". Its
**Submit** turns the switch on (or turn on `switch.‹camera›_record_audio` yourself). The repair
goes away when the switch is on, or when the camera is no longer in a share that is on.

## Notifications

Someone with a link can be told things on their phone, even when the page is closed.

**On the phone.** At the bottom of the share page, tap **Notify me** and allow notifications.
The page lists what will come. **Stop notifications** turns them off for that phone.

- **iPhone and iPad** (iOS 16.4 or later): notifications work only from the Home Screen.
  1. Open the link in Safari.
  2. Tap **Share**, then **Add to Home Screen**.
  3. Open it from the Home Screen. If the share asks for a code, sign in again there.
  4. Tap **Notify me** and allow.
- **Android**: tap **Notify me** in Chrome and allow. Adding to the Home Screen is not needed.
- The page must be on a secure (https) address, which Home Assistant Link or any other remote
  access gives you. On a plain http address it says "Notifications need a secure (https) address."

**What they are told.**

- **The doorbell.** "Someone is at the door", when the share can watch that door's camera live
  (Watch live or Watch and talk). Tapping it opens the page and starts live view of that door.
  Presses within 30 seconds count as one.
- **Your alerts.** In the panel, open the share and tap **Notifications**. Pick a device in the
  share, a condition (turns on, turns off, opens, unlocks, alarm triggered), when to tell (right
  away, or only if it stays that way for 5 minutes, 15 minutes or 1 hour), and if you like your own
  words, for example "Garage left open". Up to 10 per share.
- **"Your access ends in 1 hour."** When the share has an end date.

The title of each notification is the share's name. The text is one short sentence. No pictures.

**Who can turn them on.** Anyone holding a share with sign-in codes, once signed in: the phone is
tied to that person. On a share without codes, any phone with the link: tied to that phone and the
share. Never on a public link.

**When they stop.** When the holder taps Stop notifications or signs out; when you remove the
person; when you turn the share off, remove it, or it ends; when you make the link public; and
when the phone's push service says the phone no longer takes them. A share paused after a restore,
outside its time, or outside a person's hours keeps them but sends nothing until it is open again.

**Tapping one does not use up an open.** On a share limited to a number of opens, a page that is
already open comes to the front, and a new one is let in as the same phone that turned
notifications on, without counting another open. So a phone that has opened the share keeps
getting notifications, and can open them, after the last open is used.

**In the panel** the Notifications box shows how many phones have them on, per person, and has
**Send a test**. The share's activity shows each phone turned on or off, and each notification
sent with how many phones got it.

**Limits.** 5 phones per person and 20 per share, 200 for the home; 10 notifications per share
per minute.

## Speak to the house

Someone you share with can make a short announcement on speakers in your home: a typed message,
spoken in your home's own voice, or a voice message they record on their phone. It is one way,
from the phone to the speakers.

**Setting it up.** In a share, pick the speakers and choose **Can announce** for each:

- **Media players** (Google Cast and Nest speakers, Sonos, AirPlay speakers and HomePods through
  Home Assistant, ESPHome and other media players): See only, Can control, or Can announce. Can
  announce lets them send messages; it does not let them play, pause or change the volume (that
  is Can control).
- **Voice assistants** (Home Assistant Voice, ESPHome and other Assist satellites): See only or
  Can announce.

Announcing needs **sign-in with codes**, so every message says who sent it, and it is never on
a public link. Under *Public link and load* you can set **No spoken messages from 22:00 until
07:00** (any times you like, in your home's time zone).

**On the phone.** The share page shows **Speak to the house** at the top. They pick a speaker
or **All speakers**, then:

- **Type** a message (up to 200 characters) and tap **Send**, or
- **Record**: hold the button and let go to stop, or tap to start and tap again to stop. Up to
  20 seconds, with a timer. Then **Send** or **Record again**.

The page says where it went: "Sent to Kitchen speaker and Hall voice."

**What the speakers play.** Every message starts with "Message from Sam." in your home's voice
(the voice of your preferred Assist pipeline, or Home Assistant's default text-to-speech), then
the text or the recording. With no text-to-speech set up, voice messages start with a short
chime instead, and typed messages can't be sent.

| Speaker | Typed | Voice message | How it is sent |
|---|---|---|---|
| Google Cast, Nest | yes | yes | `media_player.play_media` with `announce` |
| Sonos | yes | yes | `media_player.play_media` with `announce` |
| AirPlay, HomePod (through Home Assistant) | yes | yes | `media_player.play_media` with `announce` |
| ESPHome and other media players | yes | yes | `media_player.play_media` with `announce` |
| Home Assistant Voice, ESPHome satellites | yes | yes | `assist_satellite.announce`, with the satellite's own chime first |
| Echo (Alexa Media Player from the Marketplace) | yes | no | Spoken by Alexa through that integration's notify service; Record is hidden for them |

Speakers whose integration supports announcements lower the music and bring it back afterwards;
others interrupt what they play. A voice message is turned into one MP3 by your home before it plays, so any
speaker that plays MP3 plays it, whatever phone recorded it. Speakers fetch it from your home's
internal address, so they must be able to reach Home Assistant on your network (they already do
for Home Assistant's own text-to-speech).

**Limits.** One message every 15 seconds per person and 20 an hour; 60 an hour for the whole
share. Recording needs the page on a secure (https) address, like the intercom's talking; on a
plain http address at home, typing still works.

**Activity.** Each message is a line in the share's activity and in the Logbook: who, which
speakers, typed or voice, and how long. The words and the recording are not kept.

## Bring an ended share back

*All the options on one page, with which one to use when: [Every way to share, switch and renew a link](SHARE-OPTIONS.md).*

An ended share's card offers the way back that fits how it ended:

| How it ended | Button | What happens |
|---|---|---|
| Its end passed | **Extend** | Choose a new end. The same link works again; people keep their codes, and a home on the link connects again by itself. |
| Its opens were used up | **Add opens** | Choose how many more. The same link works again. |
| You turned it off | **Turn on with a new link** (the main button) | The same share comes back on, with its card, settings, people and history, under a **new link**. The old link never works again. People keep their codes and sign in again on the new link; another home on the link stops with a plain message and needs the new link pasted in. |
| You turned it off | **Share again** | A new share with the same devices, access, limits, people and times, and a **new link**. People keep their codes but sign in again on the new link; another home needs the new link pasted in. The old link never works again. |
| You turned it off | **Turn on again (same link)…** | The old link works again, for anyone who still has it, including anyone you turned it off for. Xenia asks first. A backup restored later does not turn it off again. |

**Share again** is also on shares that ended or were used up. Live views, notifications and recorded messages are not brought back; they start fresh. Each step is in Activity ("You extended Guest room until Sun 18:00", "You shared Guest room again as Guest room").

### A new link, and turning a share on and off

- **New link…** on a share that is on gives it a new link now, without turning it off. Xenia asks first: "Anyone using the old link will be shut out. Make a new link?" Pages open on the old link end at once, and so do live views and notifications that were started on it; a home on it stops (paste the new link there to connect again). People keep their codes and sign in again.
- **Turning on and off** on a share's card holds two choices for that share:
  - **When this share is turned back on:** **a new link (recommended)**, or **the same link**. This decides which button comes first on the card once the share is off. A new link is the default: anyone who kept the old link stays out.
  - **Show a switch for this share** (off unless you turn it on, share by share): a Home Assistant switch named after the share, like **Guest room share**, for a dashboard or an automation. Turning it on **always** makes a new link, whatever you chose above; turning it off turns the share off. The new link is shown only in the Xenia panel, and, if you pick one, sent with a notify service of yours (your phone). The switch itself never holds the link. **Anyone who can see the switch in Home Assistant can flip it**, including non-admin users, so turn it on only for shares where that is all right.
- Every new link is written to Xenia's restore journal. If you restore an older backup, a share whose link you replaced after that backup gets yet another new link (never the old one back), and Repairs tells you which shares need their new link handed out.
- Activity says each step: "You made a new link for Guest room; the old link no longer works", "The Guest room share was turned on from its switch, with a new link".

## Ready-made shares

**Save as ready-made** on any share keeps what it shares, the access and limits, and how long it lasts, under a name: Guest room, Babysitter tonight, Neighbour while away. It never keeps people, codes or the link.

To use one: **New share → Ready-made shares → Use**, type a name, **Share**. You get a new share with a new link, called "Guest room: Anna". When it asks for codes, the name you type is the person it is for, with a new code of their own. Using one can never add a device or widen access: it makes exactly what was saved. **Edit** renames one or changes how long its shares last; to change what it shares, make a share the way you want it and save it as ready-made over the old one. **Delete** removes it; shares already made from it stay as they are.

## Make your links work from outside

A link carries your Home Assistant's address. The Xenia panel checks that address from your home (**Can people reach you?**, at the top, and before each new link) and raises a Repairs issue while links can't open from outside. It asks only your own address, never another service. Some routers can't reach their own public address from inside the home; then the check can't tell, and the share card's **last opened from outside** is the proof.

### Set the outside address

**Settings → System → Network → Home Assistant URL**: the address people reach your Home Assistant at from outside, such as `https://home.example.com`. Not a home network address (192.168…, 10…, `homeassistant.local`, `homeassistant:8123`): with one of those, or none, links only open on your Wi-Fi. Home Assistant Cloud fills this in for you when remote access is on.

### Use https

Plain `http` from outside works on a phone, but nothing is encrypted, and another Home Assistant refuses such links. If your outside address starts with `https://` but Home Assistant answers there without a certificate (for example `https://<name>.synology.me:8123` pointing straight at Home Assistant), links will not open at all. Put https in front of Home Assistant with one of these, then set the outside address to what it gives you and close the raw 8123 port on your router:

- **Home Assistant Cloud**: remote access, nothing to set up on the router.
- **A Cloudflare tunnel** (the add-on): no open port at all.
- **Your NAS or router's reverse proxy** (Synology: Login Portal → Advanced → Reverse Proxy, from `https://<name>.synology.me` to Home Assistant on port 8123, with a Let's Encrypt certificate for that name). Allow websockets, and add the proxy to `trusted_proxies` in Home Assistant's `http:` settings.
- **Nginx Proxy Manager or Caddy**, the same way.

### Certificates

A certificate the box made for itself, or one that ran out, is refused by phones. One made for another name is refused too. Use one from a public authority, such as Let's Encrypt, for the exact name in your outside address.

### Check your link works

Open a link on a phone with Wi-Fi off. The share card then shows **last opened from outside**, and whether over https.

## Receive (in another Home Assistant)

**Sidebar → Xenia → Received → paste the link** (and the code, if the share asks for one). Or **Settings → Devices & services → Xenia → Configure → Connect to a share**.

**Received** shows each connected share live, drawn with this Home Assistant's own cards. **Add a dashboard for it** puts **Shared with me** in the sidebar: one page per connected share, laid out the way the other home laid out its dashboard view, on this home's own devices. The cards are Home Assistant's own: a card from the Marketplace (formerly HACS) on the other home's view arrives as a built-in card showing the same devices. Some of those cards run code written in their settings, so they never travel between homes.

"Shared with me" has a first tab, **All shares**, with a card per share: who shared it, whether it is connected, what you can control, until when, how much history, and when news last came. Then one tab per share, headed by the same card. Two shares that include the same device give two copies, one per share, each with that share's access.

When a share was made from a dashboard view, it **follows that view**: when the owner edits the dashboard, open pages and connected homes change with it. Access never follows the dashboard. A device the owner adds to the view stays private until they add it to the share; the owner's Xenia page lists those under **Not shared yet**. If the owner deletes the dashboard, the share keeps working on the layout it was made with.

Each connection is one device; each shared item is an entity under it, of the same kind wherever Home Assistant has one, so cards, voice and automations treat it as a normal device:

| Shared item | Becomes here |
|---|---|
| sensor | sensor (with its unit) |
| binary sensor, or a light/switch/fan shared as "see only" | binary_sensor |
| light with "can control" | light, with brightness, colour and white (kelvin), as far as the light can |
| fan with "can control" | fan, with speed |
| thermostat | thermostat; with "can control": target or range, mode, presets, fan, swing, humidity, on/off, as far as the thermostat can. Readings converted to this home's unit |
| number, input number with "can control" | number |
| select, input select with "can control" | select |
| switch, input boolean, siren with "can control" | switch |
| lock with "can control" | lock, with open-the-door and its code when the lock has them (the code is checked by the lock over there) |
| cover/garage with "can control" | cover |
| alarm panel | alarm panel showing its state; with "can control": arm home, away, night and disarm, as far as the panel can. A panel that asks for a code asks for it here; the panel over there checks it |
| media player | media player with state, title, artist and volume; with "can control": play, pause, next, previous, volume, mute, on and off, as far as the player can. No browsing, no artwork |
| scene with "can control" | scene: turning it on here turns it on over there |
| script, button with "can control" | button: pressing it runs the script over there (Home Assistant has no way for an integration to add a script) |
| doorbell or other event | event: when the one over there fires, this one fires the same event type, so an automation here can trigger on it. A press that arrives more than two minutes late (after an outage) does not fire |
| anything else | sensor showing its state |

When the owner edits the share, new items appear here by themselves. If the owner renames a device, your entity keeps its id and your automations keep working. If the owner turns the share off or signs your home out, the entities become unavailable and a repair notice explains why. If the share ended, ran out of opens or was turned off, this home tries again by itself, less and less often (for a month), so it comes back when the owner extends it or turns it on again; **Try again** under Received tries at once. A share the owner shared again under a new link needs the new link pasted in.

**While the other home cannot be reached** (its internet is down, say), its devices here show **unknown**, never the last state they sent, which may be wrong by now. Pressing one fails at once with "Could not reach ‹home›. Nothing was done."; nothing is queued for later. Each connection also has a **Connection** sensor (connected, offline, ended, and when the share ends), made for widgets that show a connection only while it matters.

## Alerts and automations

Xenia tells you when someone uses a shared lock, door or alarm, when a co-owner leaves, and when an automation here could not reach another home. **Settings → Devices & services → Xenia → Configure → Alerts** sends these through **your own alert script** (phone, watch, quiet hours) instead of Home Assistant's notifications.

For automations, Xenia fires `xenia_access` (someone used a share), `xenia_link_status` (a connection changed status) and `xenia_link_unreachable` (a linked device could not be reached). Fields, the Connection sensor, the script's variables and three ready-made **blueprints** are in [docs/EVENTS.md](EVENTS.md). When someone here presses a shared device, the owner's activity shows the person your home signed in as, and who pressed it.

**Who is visiting.** Each share with sign-in codes has a sensor per person, such as `sensor.porch_dad`: `away`, `on_page`, `watching` or `talking`, with the camera they are at. A share without codes has one, `sensor.‹share›_visitors`. Automate on it like any sensor: "when Dad is watching the porch camera, turn the porch light violet." States, attributes and two examples are in [docs/EVENTS.md](EVENTS.md#who-is-visiting-person-sensors).

## History

Step **6 · History** on a share: **None**, the **last hour / 24 hours / 7 days / 30 days** (rolling), or **a set period** (from–to). Another Home Assistant can then look back at the shared devices, under **Received → History**. It sees only the shared devices, and only inside that period. One look covers at most 7 days. The phone page has no history screen yet. Home Assistant itself does not record a light's brightness or colour, so a light's history is on/off; thermostats keep their temperatures, modes and presets.

## Your home, in an open format

Xenia keeps a description of your home in the open **`.scifx`** format, in your config folder (`scifx/`): an identity for the home and for every device, the floors, rooms and things, every share as a signed permission, and a history where each line is chained to the one before. It is yours: **Xenia → Shared by me → This home** (at the bottom) **→ Export my home** gives you all of it as one file. Renaming a device in Home Assistant does not change its identity, so permissions and history keep pointing at the same thing.

The folder's `home.scifx` says what the home is (`identity`: its name and key), what it is like (`description`: floors, rooms and things), who may do what (`permissions`: the shares as signed grants) and what happened (`history`). Each file it points to is named with its fingerprint, `sha256:...`, and a `seal` fingerprints `home.scifx` itself, so a changed file shows.
