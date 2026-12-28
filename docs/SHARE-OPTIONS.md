# Every way to share, switch and renew a link

A share is what you give: some devices, how they may be used, for how long, and for whom. A **link** is how people reach it. Xenia keeps the two apart, so you can switch a share on and off, renew it, or change its link without rebuilding it.

**The one rule behind every option: a link that has stopped working never comes back by itself.** The only way to bring an old link back is **Turn on again (same link)**, which you choose on purpose and which asks first.

## At a glance

| Situation | Option | The share | The link | People |
|---|---|---|---|---|
| Its end passed | **Extend** | The same share, with a new end | **The same link** works again | Keep their codes; a linked home reconnects by itself |
| Its opens were used up | **Add opens** | The same share, with more opens | **The same link** works again | Keep their codes; a linked home reconnects by itself |
| You turned it off | **Turn on with a new link** (the main button) | The same share: card, settings, people and history | **A new link.** The old one never works again | Keep their codes and sign in again; a linked home needs the new link pasted in |
| You turned it off | **Turn on again (same link)…** (asks first) | The same share | **The old link** works again, for anyone who still has it | As before |
| Off, ended or used up | **Share again** | **A separate new share** with the same settings | A new link. The old share and link stay dead | Copied with their codes, and sign in again |
| On and running | **New link…** (asks first) | The same share, still on | **A new link now.** Anyone on the old one is shut out at once | Keep their codes and sign in again |
| Any share | **When this share is turned back on:** a new link (recommended) or the same link | Sets which button comes first once the share is off | | |
| Any share, if you want one | **A switch for this share** (opt-in, off by default) | A Home Assistant switch, e.g. **Guest room share**, for a dashboard or an automation. Off turns the share off | **On always means a new link,** shown only in the Xenia panel or sent to your phone | Keep their codes and sign in again |
| Starting fresh | **Ready-made shares** | A new share from a saved setup: pick it, type a name, Share | A new link | Never copied: the name you type becomes the person |

## Which one to use

- **A guest room, the same family visiting a few times a year:** keep one share. Turn it off after each visit, and **Turn on with a new link** before the next. Its history stays in one place.
- **A babysitter or a cleaner you call now and then:** a **ready-made share**. Each visit gets its own share, link and history.
- **"I think the link got forwarded":** **New link…** on the running share. Everyone you still want in gets the new one.
- **A visit ran a day longer:** **Extend**. Nothing changes for the guest.
- **A dashboard button for the family:** **a switch for this share**, on a share where it is all right that anyone with a Home Assistant login can flip it.

## Safety, in short

- **Every new link is a new secret.** Old links are refused after every change, and tests check this for each option. Live views, notifications and recorded messages never carry over to a new link or a new share: they start fresh.
- **Restoring a backup never brings back an older link.** Every link change is written to Xenia's restore journal first. If a backup is older than a change, the share gets yet another new link, and Home Assistant's Repairs lists the shares whose new link needs handing out.
- **A switch never holds the link or its secret.** The link appears only in the Xenia panel, or in the notify service you picked (not the general notifications every user sees).
- **Anyone who can see a switch in Home Assistant can flip it,** including users who are not admins. That is why the switch is opt-in per share. For locks and alarms, use it only if everyone with a login may give access.
- **A ready-made share can never widen access.** It makes exactly what was saved; a device that was removed is left out, never replaced.

More detail: [GUIDE.md: Bring an ended share back](GUIDE.md#bring-an-ended-share-back) · [PROTECTION.md](PROTECTION.md) · every step is also written to Activity in plain sentences.
