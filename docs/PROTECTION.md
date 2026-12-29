# What Xenia protects, and what it does not yet

The short version is in the [README](../README.md#what-it-protects). Every point here is checked by the test suites in `tools/`.

## Links, codes and guessing

- **A link is a key.** Without sign-in, anyone holding it gets exactly what the share allows, until it ends or you turn it off. Use sign-in for locks.
- **With sign-in, the link alone opens no device:** each person also needs their own code. Before signing in, the page learns only the share's name, your home's name and whether the share is open. Codes are checked on your Home Assistant. A signed-in device stays signed in until you remove that person, turn sign-in off, or the share ends.
- **Codes are hard to guess.** A code made for a person is 8 digits; one you type yourself is 6 to 32 characters. Ten wrong codes from one address in ten minutes stop that address on that share. Twenty wrong codes on one share in an hour, from anywhere, pause signing in on that share for an hour (two hours the next time that day, up to a day), and you get an alert. People already signed in keep working.
- **A device's own code** (a lock's or an alarm's) goes to the device with the one action that needs it, from the phone page or the other home. Xenia keeps it nowhere and writes it in no history. A wrong one is refused by the device.
- **Asking for the code again counts the same way.** A wrong code typed again counts as a wrong code, and five of them sign that person out everywhere, with an alert to you.
- **Wrong links are counted per address.** Ten wrong secrets or unknown shares from one address in ten minutes, and that address is refused for ten minutes, without a history line each. A request with the right secret still gets through, so one guesser on a shared network does not lock out the people who have the link.
- **The secret stays in the link's `#` part,** so browsers never send it to a server or into logs.

## What a share allows

- **Every request is checked:** the secret, the person (when sign-in is on), their time window, whether the share is off or ended, the open count, whether the device is in the share, and whether the action is allowed. Only a fixed list of actions per device type is possible; no other services, scripts or templates.
- **A limit holds whatever the action.** With a range on a device, anything that would set that value outside it is refused: *open* and *close* count as fully open and fully closed, turning a light or fan on without a value uses the highest allowed, and a toggle back to the last value or a preset is refused. The page and the other home only offer what the limit allows.
- **A shared device is the device, not its name.** Every request checks that the name still belongs to the device that was shared. Deleting a device removes it from its shares, so a new device that later takes the same name is never shared by accident.
- **"Open at most N times" is counted by your home,** not by the phone: the counted open hands out a pass, and everything after it needs that pass. A forwarded link cannot skip the count.
- **A live view ends on time.** Turning a share off, removing a person, the share's end and the close of a person's time window end open pages and connected homes at once, however busy the view is.
- **Only safe attributes are sent.** Camera picture tokens, GPS positions and user ids are never sent.

## Dashboard views

- **A view sent to another home is cut to the share:** every device it names must be in the share, or that row or card is removed. Taps and holds, visibility rules, links, images, templates, Markdown and styles (including `card_mod`) are removed too, and a card left without a shared device is dropped. The receiving home cuts it again onto its own copies, so it does not have to trust the sender either.
- **Text that stays:** a card's title, name or heading, when it is plain text of at most 60 characters with no link in it. The other home can still write a short line of its own on that dashboard.
- **Home Assistant's own cards only.** Some cards from HACS run code written in their settings, in the browser of whoever views them. So a HACS card always arrives as a built-in card (a tile or a list) showing the same devices. There is no way to turn this off: the 1.0.2 options *Let other homes use HACS cards from this view* and *Show HACS cards from this home* are gone, and a share or connection that had them on now works as if they were off.

## Home to home

- **Both homes prove their keys before anything is said.** The receiving home asks with its own key and a fresh number, and without the link's secret. Your home answers with a signature over both homes' keys and both numbers. The receiving home checks it against the key it pinned when the link was added, then proves its own key the same way.
- **The secret never crosses the wire between homes.** Both homes work out a key for that one connection from the secret, both numbers and both homes' keys. The receiving home shows it has that key instead of sending the secret, and every request, reply and live update after that carries a code made with it.
- **What that means for an address taken over by someone else** (a lapsed name, a hostile proxy): it cannot answer as your home, cannot learn the secret, and cannot change what is shown or done, even if it passes the traffic on to your real home. It can still read what passes through it (states, actions, a lock or alarm code typed in the receiving home) and cut the connection, or end it as "not valid". Links must use https outside the home network.
- **The first home to connect is pinned to the share.** Another home with the same link is refused. On a share with sign-in, a home is pinned only once it has signed in, so someone with the link but no code cannot take it for their home. You can let the link go to another home, or refuse phones on it.
- **One protocol, `scifx/1`.** Each answer says it, and a home speaking another version is refused with one sentence.
- **What a home accepts from another is capped:** a reply or a live update of at most 4 MB, read to its end; 500 shared things in a reply and 500 ever on one connection; names and other text cut to 200 characters; a few flat attributes per thing; dashboard views at most 30 levels deep and 400 KB; at most 256 key events. One connection that sends something broken does not take the others down.
- **Who pressed it in another home** is what that home reports. It is shown as information, not proof; the proven part is which home it was and which person that home signed in as.

## Your home's records

- **Shares are signed with your home's own key,** including who is allowed in and exactly which devices. A share changed on disk outside Home Assistant is refused, and stays refused: renaming or deleting one of its devices, or editing it in Xenia, does not sign it again. The key is in the same config folder, so this catches accidental edits and partial restores, not someone who can write to that folder. Sign-ins, open passes, home connections and how a share looks (its layout, name and HACS setting) are not signed; none of them widens what a share allows.
- **Every open, sign-in, action and refusal is logged** in the home's history (`config/scifx/history/access/`), and on screen under Activity. Each value in a line is cut to 200 characters; a device or action name a holder sends is written only when it looks like one. Refusals are written one by one up to 30 per share in ten minutes, then counted. A month past 64 MB keeps your own lines and every action, and counts the rest (opens, refusals, Wi-Fi reads, sign-ins and the like); past 256 MB, actions are counted too and only your own lines are written one by one. Requests larger than 16 KB are refused before anything is written, except the two that carry media: a live view's offer (at most 48 KB) and a recorded voice message (at most 1.5 MB, checked by its size before it is read and while it is read).
- **History is read at most three requests at a time per share,** one at a time and 20 a minute for each person or home, so it cannot load your recorder and one holder cannot keep the others out.
- **A share can be ended; an export is a copy.** Turning a share off ends live access at once. What was already copied out, an export of your home or a history someone saved, cannot be called back.
- **Restoring an older Home Assistant backup does not bring back shares you turned off since.** Xenia keeps a journal outside what a restore replaces: revoked shares stay revoked, control shares changed since the backup are paused until you confirm them, and use counts never go down. On a new box, where Xenia can't tell, control shares pause and view shares keep working. **Turn on again** is written to the same journal, so a restore of a backup made while a share was off brings it back on as you left it (its control paused until you confirm it if it changed since), and never turns it back on when you turned it off after that.
- **A new link is a new secret, for good.** New link, Turn on with a new link and a share's switch keep the same share but make a new secret; the old link and every sign-in, open pass and home connection made with it stop at once (open pages, live views, notifications turned on under the old link and connected homes included). People keep their codes; a home on the link is unpinned and must paste the new link. Each new link is written to the journal (as a tag of the secret, never the secret), so restoring a backup made before it gives the share yet another new secret instead of bringing the old one back. A share changed on disk is never signed again by a restore.
- **A share's switch can be flipped by anyone who can see it.** Home Assistant does not limit switches by user, so "Show a switch for this share" is off unless you turn it on, share by share. Turning it on always makes a new link and never brings an old one back; the link is never in the switch's state or attributes, only in the admin panel and the notify service you chose (the notification every user sees can't be chosen). Someone who can flip it can still turn the share on or off: choose it only where that is all right, and not for locks or alarms unless everyone with a Home Assistant login may give access.
- **Share again always makes a new secret.** The old link of a share you turned off never works again unless you choose **Turn on again**, which warns that everyone with the old link gets back in. A ready-made share keeps no secret, person or code, and using one can't add a device or widen access.
- **Make a recovery kit** (Xenia → Shared by me → This home, at the bottom): a passphrase-encrypted file holding your home's next key. If the box is lost, the kit lets a new box keep the home's name and its links. Without a kit, links held by others stop working and the home gets a new name. A lock share without a saved kit shows a warning.

## Load

- **Live views:** at most 20 per share unless you set another number, 10 per address or per home across every share, and 200 for the whole home, with the last 20 kept for connected homes. A share's own limits apply first. A phone that hits a limit sees "Busy right now" and tries again by itself.
- **Addresses** come from Home Assistant's own view of the request (IPv6 counted per /64 network). Every share allows at most 240 requests a minute from one address unless you set another limit (public shares: 20); the phone page uses a small fraction of that. Behind some proxies many people share one address; set the per-minute limit with that in mind.
- **Truly public, widely seen links** are still better served from somewhere other than your home. Not built yet.

## Intercom (live video and talk)

| What could go wrong | What stops it |
|---|---|
| Someone with a picture-only share asks for live video | Every live request is judged on the server like an action: secret, time window, sign-in, the person's hours, the open pass, the home on the link, and the camera's level in the share (`watch` or `talk`). See picture is refused with `no_live`. |
| A watch-only page is edited to send its microphone | The server rewrites the page's offer before the camera sees it: every audio and video section the page offered to send becomes receive-only (`sendrecv` to `recvonly`, `sendonly` to `inactive`) and its stream ids are removed. The camera's answer is checked too: on watch it may not ask to receive sound, or the live view is closed. Video is always receive-only, also on talk. |
| Someone talks through the door without the owner knowing who | Talk needs sign-in with codes (never on a public link), every talk is written to the share's activity with the person's name, and the owner is notified when someone starts talking. |
| Relay (TURN) credentials leak to anyone with the link | The relay list comes from the camera's own client configuration and is handed over only when a holder with watch or talk starts a live view of that camera. `/state`, `/home`, `/events` and the panel never carry it. The credentials are the short-lived ones Home Assistant gets. |
| A live view outlives the permission | The home keeps the list of open live views and closes them itself (Home Assistant's `close_webrtc_session`): when the share is turned off, paused, ends or leaves its window; when the camera leaves the share or is lowered from talk; when the person is removed, signed out or outside their hours; when the camera stops; after 45 seconds without a ping; and after 10 minutes. Each live view is re-judged on every change to the share and every 5 seconds. |
| Another holder takes over a live view | A live view id is 32 random bytes, bound to the share and, with sign-in, to the person's session. Other pages of the same share only see a hash of it. |
| A link is used to load the home's upload or the camera | At most 2 live views per share and 4 per home at once; at most 12 live views started per share per minute; one offer per live view; at most 64 candidates each way; offers over 32 KB or with more than 6 sections are refused; candidates with line breaks are refused, so nothing can be added to the camera's SDP through them. |
| A public link shows live video | A public share, a summaries share and a zone-only share can't have watch or talk; making a share public turns its cameras back to See picture. |
| The video or sound is kept | Xenia records nothing. Video, the camera's sound and the phone's microphone go between the phone and the camera (go2rtc or the camera's own WebRTC). |
| The doorbell tells the wrong people | A ring reaches only the open pages of active, unpaused shares that can watch a camera on the same device as the doorbell (or that hold the doorbell itself next to a live camera). It carries the camera and the time, nothing else. One ring per camera per 10 seconds. |
| A talk outlives the permission | Talking is the microphone track of the live view itself: when the live view ends for any reason above, the talk ends with it. |
| Xenia reaches into another integration (Reolink's login, its connection) | It does not. Since 1.0.3 Xenia talks only through Home Assistant's own camera two-way audio, and never uses another integration's connection, session or private parts. The share page opens no WebSocket. |

## Notifications (web push)

**What Apple, Google, Mozilla or Microsoft see.** That this home sent a notification to a phone,
when, and its size (padded to steps of 256 bytes). The content is encrypted end to end for that
phone (RFC 8291, aes128gcm); only the phone can read it. They also see the home's own key for
notifications and the contact field of each send, which is the external https address set in Home Assistant (never one a request names). Never a
person's e-mail.

**What is stored.** In `.storage/xenia.push`, next to Home Assistant's other private files: the
home's notification key (made once), and per phone the push address and its two keys, the share,
and the person and sign-in session it belongs to. Not in the `scifx` folder, not in its export,
not in the history. Other holders never see them; the owner sees only how many phones, per person.
The history gets one line per phone turned on or off (with why) and one per notification sent
(what kind, how many phones), never an address.

| What could go wrong | What stops it |
|---|---|
| Someone without the share subscribes | "Notify me" is judged like everything else on the share: secret, time window, sign-in, the person's hours, the open pass, the home on the link. Never on a public link. With codes, the phone is tied to the person and to the session it signed in with. |
| Notifications outlive the permission | Deleted when the holder stops them or signs out, the person is removed, the share is turned off, removed, ends, goes public or starts asking for codes, and when the push service answers 404 or 410. Checked on every change to the share, every minute, and again before each send. Paused, not open yet or outside hours: kept, but nothing is sent. Opens used up: still sent, since that phone has opened the share already (see the tapped notification below). |
| A link holder makes the home call into its own network | Only push addresses at the known push services are taken (Google, Apple, Mozilla, Microsoft; https on port 443, no user or password in the address). Redirects are not followed. Anything else is refused. |
| Notifications tell more than the share shows | Alerts can only be about devices in the share. The title is the share's name; the text is one short sentence made by the home or written by the owner (at most 80 characters, no device ids). No pictures, no entity ids, no states beyond the sentence. A doorbell notification names the door only by a hash the page can match. |
| Someone floods a phone or the home | One ring per door per 30 seconds; 10 notifications per share per minute; 120 sends per minute for the home; 5 phones per person (or per address on a share without sign-in), 20 per share, 200 per home; 10 "Notify me" per share per minute. Sends run in the background with a 10 second limit; a failure never holds anything up. |
| A tapped notification opens something else | The service worker only opens this share's own page; the page reads the share's secret from the phone's own storage. The notification carries no secret. |
| A tapped notification uses up an open, or opens a share for someone else | A page already open is brought forward, nothing counted. A new window says it came from a notification and shows the home it is the phone that turned notifications on: the subscription's own secret (16 random bytes made by that browser, held only by it and your home). With codes it must also be the same person and the same sign-in. The home then hands that window a pass without counting an open, and writes an open line marked "via notification". Anything else opens the usual, counted way. |
| The home-screen app gives the share's name away | The app's manifest is served only to an address with a tag that only holders are given. Without it: 404. |

## Speak to the house (spoken messages)

| What could go wrong | What stops it |
|---|---|
| Someone with the link speaks in the house without being known | The `announce` level needs sign-in with codes and is refused on public, summaries and zone-only shares (`check_scoping`, `check_public`; making a share public turns speakers back to See only). Every message is judged on the server like an action: secret, time window, sign-in, the person's hours, the open pass, the home on the link, a paused share. It starts with "Message from" and the name the owner gave that person, in the home's own voice. |
| A message goes to a speaker the owner did not choose | Only speakers at the `announce` level in that share, still bound to the device that was shared. One speaker outside the share refuses the whole message. `control` on a media player does not include announcing, and `announce` does not include play, pause or volume. |
| Speakers are used to wake or harass the house | One message every 15 s per person, 20 an hour per person, 60 an hour per share. Quiet hours per share ("no spoken messages from 22:00 until 07:00", the home's time zone), signed with the share like its other limits. Typed text at most 200 characters, recordings at most 20 seconds. |
| A file that is not a recording is uploaded and played | Only WebM, Ogg and MP4 audio, and the declared type must match the file's first bytes. At most 1.5 MB, read in full and capped while reading. The home decodes the whole recording (PyAV) before anything plays and refuses one that does not decode, is longer than 20 seconds or shorter than half a second; then it writes a new MP3 itself. A recording counts as a message before it is read, so one that fails uses up a message too; one share decodes one recording at a time. A speaker never receives the uploaded bytes (except Google Cast speakers on a home without PyAV, which never happens on a stock install). |
| Typed text steers the voice (SSML, markup) | Control and format characters and markup characters (angle brackets, ampersand, braces, square brackets, backslash, backtick, vertical bar, caret) are removed before the text is spoken; a message longer than 200 characters is refused, never cut. |
| The audio address leaks or is guessed | Each file has a 256-bit random name and is served only on a path signed by Home Assistant (`async_sign_path`, the same signing Home Assistant uses for its own media), valid 5 minutes. Without the signature the address answers 401; an unknown or expired name answers 404. The address uses the home's internal URL, for speakers on the home network. `/state`, `/events` and the panel never carry it. |
| The message is kept | The file is deleted after 5 minutes, and at once when the share is turned off or ends or loses its speakers. Typed text is spoken with Home Assistant's text-to-speech cache off, so it is not written to the TTS cache folder (Home Assistant keeps the audio in memory for a few minutes, as for any spoken text). Activity lines and the Logbook say who, which speakers, typed or voice and how long (characters or seconds), never the words or the sound, because the owner should know the house was spoken to, not read people's messages. Nothing is written to Home Assistant's log about the content. |
| An Echo is sent something it can't play | Echo speakers from the Alexa Media Player integration are recognised by their integration (platform `alexa_media`), never by their name. They get typed text only, through that integration's `notify.alexa_media` service; a voice message to them is refused (`typed_only`) and the page hides Record for them. |
| A session outlives the permission | Every message is judged when it is sent, so removing the person, signing them out, turning the share off, lowering the speaker to See only or their hours ending stops the next message. Nothing stays open between messages. |

## What it does not cover

- **A share covers only Xenia's own door.** Anyone with your Home Assistant app, a Home Assistant login or a long-lived token goes past every share and limit. Home Assistant's own non-admin users can still control every device.
- **The phone page runs on your Home Assistant's address.** It is strict about what it loads and puts no markup from anyone on screen, but it shares its origin with your Home Assistant.
- **Asking for the code again** proves the person is at the phone now, not that a second device agrees: it is the same code, typed again, not a separate second factor.
- **Expiry and time windows use your home's clock.** A home whose clock is wrong ends shares at the wrong time.
- **Not yet:** approving each request as it happens, a separate second factor.
