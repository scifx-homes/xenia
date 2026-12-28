# Xenia events, entities and alerts, for automations

Xenia is the part that shares between homes. Notifications, dashboards and routines stay yours;
these are the places they plug in.

## Events

### `xenia_access` (fired in the home that shares)

Someone used a share. One event per sign-in or action, and one per open (the same person or address opening the page again within 5 minutes fires no second one).

| Field | Meaning |
|---|---|
| `share` | the share's id |
| `label` | the share's name |
| `what` | `open`, `signin` or `act`; `live` and `live_end` (a live view of a camera started, ended); `talk` (someone started talking through a camera, each time the microphone goes on); `announce` (a spoken message was sent) |
| `who` | the person's name, when the share uses sign-in |
| `entity_id`, `action` | for `act`: which device, and what was done (`unlock`, `turn_on`...) |
| `entity_id` | for `live`, `live_end` and `talk`: the camera |
| `by` | for `act` from another home: who pressed it there, when that home says so |
| `seconds`, `why`, `talked` | for `live_end`: how long, why it ended (`closed`, `time_up`, `silent`, `revoked`, `signed_out`...), and whether they talked |
| `to`, `kind` | for `announce`: every speaker (`entity_id` is the first), and `text` or `voice`; never the words |

### `xenia_link_status` (fired in the home that receives)

A connection to another home's share changed status.

| Field | Meaning |
|---|---|
| `link_id` | the connection |
| `title` | its name here |
| `home` | the other home's name |
| `status` | `connecting`, `live`, `offline`; `this_old` or `other_old` when one of the two homes needs a newer Xenia (retried every 10 minutes); or why it ended: `revoked`, `expired`, `used_up`, `not_yet`, `signed_out`, `invalid`, `wrong_home`, `other_home`, `not_co_owner`, `home_only`, `new_link` (the other home made a new link: paste it to connect again) |
| `was` | the status before |
| `say` | one sentence for a person |

### `xenia_link_unreachable` (fired in the home that receives)

Something here asked a linked device to act while the other home could not be reached.
Nothing was done, and nothing is queued for later.

| Field | Meaning |
|---|---|
| `link_id`, `home` | the connection and the other home |
| `entity_id` | the linked device here |
| `action` | what was asked (`unlock`, `turn_off`...) |
| `by` | the person who pressed it, or empty when an automation or script asked |

The service call itself also fails with "Could not reach ‹home›. Nothing was done.", so a
person sees it at once and an automation's trace shows it.

## A shared doorbell

A shared doorbell (or any event entity) arrives as an `event` entity. When the one in the
other home fires, this one fires the same event type, so it triggers automations here like a
doorbell of your own:

```yaml
triggers:
  - trigger: state
    entity_id: event.sams_house_front_doorbell
    not_from: [unavailable, unknown]
actions:
  - action: notify.notify
    data:
      message: "Someone rang at Sam's."
```

A press that reaches this home more than two minutes late (the link was down) does not fire.

## While the other home is offline

Linked devices stay **available**, with state **unknown**: never the last value it sent, which
may be wrong by now. Their live readings (temperature, brightness, position...) are dropped
too, and the attribute `last_seen` says when the other home was last heard from. A tap still
reaches Xenia and fails loudly (above). Once the share is over (turned off, ended, signed
out), they become **unavailable**.

## The Connection sensor

Every connection has a sensor on its device, `sensor.‹name›_connection`:

| State | Meaning |
|---|---|
| `live` | connected, what you see is current |
| `connecting` | starting |
| `offline` | the other home cannot be reached right now; Xenia keeps retrying |
| `update_needed` | one of the two homes needs a newer Xenia |
| `ended` | the share is over for this home; `reason` says why |

Attributes: `link_id` (the same id as in the events), `home`, `share`, `reason`, `say`, `ends_at` (when the share ends, if it does),
`signed_in_as`, `last_seen`.

Made for widgets that show a connection only while it matters, e.g. a conditional card that
appears when `ends_at` is within a day or the state is not `live`.

## Who is visiting: person sensors

In the home that shares, every share with sign-in codes is a device named after the share,
with one sensor per person: `sensor.‹share›_‹person›`, e.g. `sensor.porch_dad` for Dad on the
share Porch. A share without sign-in has one sensor for anyone with the link,
`sensor.‹share›_visitors`. They follow the share: a person added gets a sensor, a person removed
loses it, and removing the share removes its device. A share that is turned off or has ended
makes its sensors **unavailable**.

| State | Meaning |
|---|---|
| `away` | none of their share pages is open |
| `on_page` | their share page is open |
| `watching` | a live view they started is running |
| `talking` | they are talking through a camera of the share right now |

The strongest one holds: `talking`, then `watching`, then `on_page`. A page that is closed
counts as `away` at once, or within 25 seconds when the phone simply loses its connection.
Another home connected to the share is not a person on a page and does not count.

Attributes: `share` (its name), `share_id` (the same id as in the events), `person` (empty on
a Visitors sensor), `camera` (the entity id of the camera being watched or talked through),
`camera_name` (that camera's name, as on your dashboards), `since` (when this state began) and
`last_seen` (the last time they used the share; it survives a restart). Only
the names you typed are there: never a code, a session or an address. Each time talking starts,
`xenia_access` also fires with `what: talk`, for an instant trigger.

Dad is watching or talking on the porch: the porch light turns violet, and warm white again
when he leaves.

```yaml
alias: Dad is at the porch
mode: restart
triggers:
  - trigger: state
    entity_id: sensor.porch_dad
    to: [watching, talking]
    id: here
  - trigger: state
    entity_id: sensor.porch_dad
    from: [watching, talking]
    not_to: [watching, talking]
    id: gone
actions:
  - choose:
      - conditions:
          - condition: trigger
            id: here
        sequence:
          - action: light.turn_on
            target:
              entity_id: light.porch
            data:
              hs_color: [280, 70]
              brightness_pct: 80
    default:
      - action: light.turn_on
        target:
          entity_id: light.porch
        data:
          color_temp_kelvin: 2700
          brightness_pct: 80
```

Someone talks through the front door camera: pause the music in the living room.

```yaml
alias: Pause the music while someone talks at the door
triggers:
  - trigger: event
    event_type: xenia_access
    event_data:
      what: talk
      entity_id: camera.front_door
actions:
  - action: media_player.media_pause
    target:
      entity_id: media_player.living_room
```

## Activity: every history line, in words

Everything Xenia does for a share is one line in your home's history
(`<config>/scifx/history/access/YYYY-MM.jsonl`), each line chained to the one before by its
hash. The **Activity** tab in the Xenia panel reads it back, newest first, a day at a time:
filters for the groups below, one share, one person, a date range, and search over the
sentences. Tap a line for everything it holds.

- **Verified** at the top means the chain was walked and no line was changed, removed or
  put in. If one was, the tab says exactly where: the month file, the line, its time.
- **Needs attention** sums up the last 7 days: lockouts, repeated refusals, homes that could
  not prove their key, key changes, and alerts. Dismissing an item is kept with your shares,
  not in the history; it comes back when something new happens to it.
- **Export CSV** downloads what the filter shows (at most 50,000 rows). A cell that starts
  with `=`, `+`, `-` or `@` gets a leading `'`, so a spreadsheet shows it and does not run it.
- **Keep activity for** 3, 6, 12 (the default) or 24 months, or forever. Older months are
  removed as whole files, once a day, and a `pruned` line, signed with your home's key, says
  which files went and where the chain now starts. The rest still verifies.

The history never holds a link's secret, a code or a session. Search looks only at the
sentences and the names shown with them.

Each line has a **source**: `phone` (someone with the link, on a page), `home` (another Home
Assistant on the link), `assistant` (an assistant using the share), `owner` (you, in the
panel or in this Home Assistant) or `system` (Xenia itself). A kind this version does not
know is still listed, under Other, with its name in words.

The same words are used in Home Assistant's Logbook for `xenia_access` events ("Sam
asked to unlock it via Weekend sitter").

An action is said as **asked**: Home Assistant accepting the command is not the device doing
it (a cloud lock can accept "unlock" and stay locked). What the device then did is its own
line in its history.

| Kind | Group | Sentence (sample names) |
|---|---|---|
| `open` | Sign-ins | Sam opened Weekend sitter |
| `signin` | Sign-ins | Sam signed in to Weekend sitter |
| `signout` | Sign-ins | Sam signed out of Weekend sitter |
| `act` | Actions | Sam asked to unlock Front door lock |
| `failed` | Actions | Front door lock did not respond |
| `owner_act` | Actions | Jordan changed Front door lock to unlocked |
| `snapshot` | Actions | Sam looked at a picture from Front door camera |
| `history` | Actions | Sam looked at the history of Front door lock |
| `credential` | Actions | Sam looked at the Wi-Fi details on Weekend sitter |
| `refused` | Refused and lockouts | Sam was refused at Front door lock: outside their times |
| `codes_paused` | Refused and lockouts | Too many wrong codes: signing in to Weekend sitter is paused until Sat 05 Dec 18:00 |
| `signed_out` | Refused and lockouts | Sam was signed out of Weekend sitter after wrong codes |
| `stream` | Live and talk | Sam watched Weekend sitter live |
| `live` | Live and talk | Sam started live video at Front door camera |
| `live_end` | Live and talk | Sam talked at Front door camera for 42 s |
| `talk` | Live and talk | Sam started talking at Front door camera |
| `ring` | Live and talk | Front door camera rang (Weekend sitter) |
| `announce` | Announcements | Jordan announced on Kitchen speaker |
| `push` | Notifications | Sent a doorbell notification for Weekend sitter to 2 phones |
| `push_on` | Notifications | Sam turned on notifications from Weekend sitter |
| `push_off` | Notifications | Sam turned off notifications from Weekend sitter |
| `push_rules` | Notifications | You changed the notification rules of Weekend sitter |
| `alert` | Alerts | Alert: Shared device used |
| `restore_found` | Alerts | An older backup was restored: 1 share turned off again, 1 share paused until you confirm |
| `revoked_again` | Alerts | Weekend sitter was turned off again after a restore |
| `paused` | Alerts | Weekend sitter is paused until you confirm it |
| `reopened` | Alerts | Weekend sitter was turned on again after a restore, as you had left it |
| `new_link_restored` | Alerts | Weekend sitter got a new link after a restore, so no older link works. Give out the new link |
| `over_budget` | Alerts | This month's activity is full: 120 opens and refusals were counted, not listed |
| `created` | Owner changes | You created Weekend sitter |
| `edited` | Owner changes | You changed Weekend sitter |
| `updated` | Owner changes | You changed Weekend sitter |
| `revoked` | Owner changes | You turned off Weekend sitter |
| `deleted` | Owner changes | You removed Weekend sitter |
| `renamed` | Owner changes | A device was renamed from Hall to Hallway; Weekend sitter follows it |
| `removed` | Owner changes | Front door lock was deleted from Home Assistant, so it left Weekend sitter |
| `person_added` | Owner changes | You added Sam to Weekend sitter |
| `person_windows` | Owner changes | You changed Sam's times on Weekend sitter |
| `person_removed` | Owner changes | You removed Sam from Weekend sitter |
| `confirmed` | Owner changes | You confirmed Weekend sitter after a restore |
| `extended` | Owner changes | You extended Weekend sitter until Sat 05 Dec 18:00 |
| `opens_added` | Owner changes | You added 5 opens to Weekend sitter |
| `shared_again` | Owner changes | You shared Weekend sitter again as Weekend sitter (again) |
| `copied` | Owner changes | You created Weekend sitter, copied from Weekend sitter |
| `turned_on_again` | Owner changes | You turned Weekend sitter on again |
| `turned_on_new_link` | Owner changes | You turned Weekend sitter on again with a new link; the old link no longer works |
| `new_link` | Owner changes | You made a new link for Weekend sitter; the old link no longer works |
| `switched_on` | Owner changes | The Weekend sitter share was turned on from its switch by Anna, with a new link |
| `switched_off` | Owner changes | The Weekend sitter share was turned off from its switch by Anna |
| `link_sent` | Notifications | The new link for Weekend sitter was sent with notify.mobile_app_anna |
| `link_not_sent` | Alerts | The new link for Weekend sitter could not be sent with notify.mobile_app_anna; copy it from the Xenia panel |
| `back_on_set` | Owner changes | You chose a new link for when Weekend sitter is turned back on |
| `switch_shown` | Owner changes | You showed a switch for Weekend sitter that sends its new link with notify.mobile_app_anna |
| `switch_hidden` | Owner changes | You took away the switch for Weekend sitter |
| `preset_saved` | Owner changes | You saved Weekend sitter as the ready-made share Guest room |
| `preset_changed` | Owner changes | You changed the ready-made share Guest room |
| `preset_deleted` | Owner changes | You deleted the ready-made share Guest room |
| `from_preset` | Owner changes | You shared Weekend sitter from the ready-made share Guest room |
| `kit_made` | Owner changes | You made a recovery kit |
| `kit_saved` | Owner changes | You confirmed the recovery kit is saved |
| `key_rotated` | Owner changes | You replaced this home's key: the old one may be stolen |
| `recovered` | Owner changes | This home was recovered on a new box (the old one was stolen) |
| `exported` | Owner changes | You exported the home |
| `pruned` | Owner changes | Activity through 2025-11 was removed (retention) |
| `retention` | Owner changes | You set activity to be kept for 12 months |
| `home_pinned` | Links between homes | Jordan's home started using Weekend sitter |
| `home_left` | Links between homes | Jordan's home disconnected from Weekend sitter |
| `co_owner_joined` | Links between homes | Jordan's home connected to Weekend sitter as co-owner |
| `co_owner_left` | Links between homes | Co-owner Jordan's home left Weekend sitter |
| `co_owner_set` | Links between homes | You made Jordan's home co-owner of Weekend sitter |
| `co_owner_withdrawn` | Links between homes | You withdrew co-ownership of Weekend sitter from Jordan's home |
| `home_forgotten` | Links between homes | You let Jordan's home go from Weekend sitter |
| `home_required` | Links between homes | Only the home on the link may use Weekend sitter now |
| `home_not_required` | Links between homes | Phones may use Weekend sitter again |
| `home_rekeyed` | Links between homes | Jordan's home changed its key on Weekend sitter |
| `peer_rekeyed` | Links between homes | Jordan's home changed its key; the link here follows it |
| `link_refused` | Links between homes | Jordan's home made a new link for Grandma's lights, so the old one stopped here. Paste the new link to connect again |
| `placed` | Actions | Sam (Jordan) placed a thing of Weekend sitter |
| `place_shown` | Owner changes | You set how much of where things are Weekend sitter shows (none) |
| `place_bound` | Owner changes | You changed where a thing is |
| `started` | Other | Xenia started |
| `stopped` | Other | Xenia stopped |
| `count (open)` | Sign-ins | Weekend sitter was opened 3 times |
| `count (stream)` | Live and talk | Weekend sitter was watched live 3 times |
| `count (refused)` | Refused and lockouts | Weekend sitter refused 3 requests: wrong code |

`count` lines are a quiet share's opens, live views or refusals, written once an hour as a
number instead of a line each.

Counts in history lines are named for what they count (`times`, `devices`); `n` is always the
line's own number in the chain. An `open` with `via: notification` is a tapped notification
reopening the page on the phone that turned notifications on; it is not counted as an open.

## Your own alert script

**Settings → Devices & services → Xenia → Configure → Alerts.** Pick the script you already
use for alerts. Xenia runs it with these variables:

| Variable | Value |
|---|---|
| `title` | short, e.g. "Xenia: shared device used" |
| `message` | one or two sentences, plain text |
| `tag` | the same for the same subject, so a newer alert can replace the older one |
| `importance` | `info`, `important` or `critical` |
| `actions` | buttons to offer, as `[{"action": id, "title": label}]`; empty for now |

Xenia sends: a shared lock, door or alarm was used (`important`); a co-owner left or withdrew
(`important`); an automation here could not reach a linked device (`important`); many wrong codes
paused signing in on a share, or signed a person out (`important`).
With no script chosen, or when the script fails, the alert goes to Home Assistant's
notifications instead. An alert is never dropped, and each one is also a line in Activity (Alerts).

A minimal script that sends to one phone:

```yaml
xenia_alert:
  alias: Xenia alert
  mode: queued
  fields: {title: {}, message: {}, tag: {}, importance: {}, actions: {}}
  sequence:
    - action: notify.mobile_app_my_phone
      data:
        title: "{{ title }}"
        message: "{{ message }}"
        data:
          tag: "{{ tag }}"
          push:
            interruption-level: "{{ 'time-sensitive' if importance != 'info' else 'active' }}"
```

## Blueprints

Ready-made automations in [`blueprints/automation/xenia/`](../blueprints/automation/xenia/):

- **Shared device used:** tell me when someone uses a device I share (in the sharing home).
- **Linked home unreachable:** tell me when something here could not reach another home's device.
- **Share ending soon:** tell me before a share I hold ends.

Import one: **Settings → Automations & scenes → Blueprints → Import blueprint**, with the
file's raw link from GitHub.
