# Translating Xenia

Xenia's words live in two places. Each language is one file in each place, named by its language code (`de.json` for German, `pt-BR.json` for Brazilian Portuguese).

| What | Where | Original |
|---|---|---|
| The Xenia panel, the "Shared with me" dashboard, the phone page (what a guest sees), notifications, the intercom and "Speak to the house" | `custom_components/xenia/www/i18n/` | `en.json` |
| Setting Xenia up in Home Assistant (Settings > Devices & services: the config flow, options, repairs) | `custom_components/xenia/translations/` | `en.json` (from `strings.json`) |

The second place is Home Assistant's own place for an integration's translations; it works the way every integration's does.

## Add a language

1. Copy `custom_components/xenia/www/i18n/en.json` to `custom_components/xenia/www/i18n/de.json`.
2. Copy `custom_components/xenia/translations/en.json` to `custom_components/xenia/translations/de.json`.
3. Translate the text on the right of each `"key": "text"`. Leave the keys, and anything in `{curly brackets}`, as they are.

**You don't have to translate everything.** A key you leave out, or delete, is shown in English, so a partial translation is fine and can grow over time. Delete the keys you haven't translated yet rather than leaving English in your file; then a later change to the English shows up straight away.

### What the file looks like

```json
{
  "share_card": {
    "copy_link": "Copy link",
    "ends_in_left": "ends in {left}",
    "n_people": { "one": "{n} person", "other": "{n} people" }
  }
}
```

- The keys are grouped by screen: `shared`, `share_card`, `people`, `activity`, `form` (New share), `received`, `page` (the phone page), `page_push`, `page_intercom`, `page_announce`, `page_html`, `dashboard`, and `common` (words used on several screens).
- `{left}`, `{name}`, `{n}` are filled in by Xenia: a time, a name, a number. Keep every one of them; you can move them anywhere in the sentence.
- A value with `"one"` and `"other"` is a plural. Write the forms your language has (`zero`, `one`, `two`, `few`, `many`, `other`, as in the [Unicode plural rules](https://www.unicode.org/cldr/charts/latest/supplemental/language_plural_rules.html)); `other` is required.
- A few values start or end with a space (`" from {source}"`): they are joined to the words around them. Keep the space.
- Words are shown as plain text, never as HTML.

### Which language is shown

- **The panel and the dashboard** use the language set in your Home Assistant profile. `de-AT` uses `de-AT.json` if there is one, otherwise `de.json`. English variants (`en-GB`) use `en.json`.
- **The phone page** uses the language of the guest's browser (its first choice that Xenia has words for), chosen by the home when it sends the page.
- **Dates and times** are written by the browser, not by these files. On the panel and the dashboard they follow the profile's language (`de-AT`: 04.03.2027, 19:05), even before its words are translated; when the profile's language is the browser's own (English profile, en-GB browser), the browser's own way stays. On the phone page they follow the guest's browser. Nothing to translate for them.

### What is not in these files yet

These stay in English for now, whatever the language:

- Sentences the home's server writes and the panel or the page shows as they come: the lines in Activity, error messages, the reasons a home or a phone was refused, and what another home says about its share.
- The names of Xenia's devices, and anything Home Assistant shows beyond what it translates itself from `translations/`.

## Test it locally

1. Check the file:

   ```
   python tools/check_i18n.py
   ```

   It fails if your file has a key that English doesn't have (a typo, or a key that was renamed), a `{placeholder}` that differs from the English one, or a plural without `other`. It also prints how many keys are translated. Node.js is needed for its last part.

2. See it: copy `custom_components/xenia` into a test Home Assistant's `config/custom_components/`, restart it, set your profile's language, and open the Xenia panel. Reload the page after changing the file (the panel loads its words when it opens; if the old words stay, the browser kept them: reload with Ctrl+Shift+R). For the phone page, open a share link in a browser set to your language.

## How to contribute a translation

1. Fork [scifx-homes/xenia](https://github.com/scifx-homes/xenia) on GitHub.
2. Add `custom_components/xenia/www/i18n/<lang>.json` (and, if you like, `custom_components/xenia/translations/<lang>.json` for setting Xenia up). Start with the keys you have time for.
3. Run `python tools/check_i18n.py` and fix anything it says fails.
4. Open a pull request. Say which language it is and how you'd like to be credited.

A later Xenia may add, change or remove English words. New keys show in English in your language until you add them. A key English no longer has makes `check_i18n.py` fail for your file: delete it there. `check_i18n.py` prints how many keys your file has.

## Credit

Translators are credited by name in the [CHANGELOG](../CHANGELOG.md) in the release that brings their language. Say in your pull request how you'd like to be named.

## For developers

- In the scripts, every word on screen is `tr("group.key", { name: value })` (the `t(key, vars)` helper in `www/i18n.js`, called `tr` so it never collides with a local `t`). Plurals take `n`: `tr("share_card.n_people", { n: people.length })`.
- A table of words at the top of a file is `const TABS = lazy(() => [...])`, used as `TABS()`, so it follows a language switch.
- `python tools/check_i18n.py` fails if English is hard-coded in a script or in `share.html`, if a key used is missing from `en.json` (or one in it is unused), or if a call's values don't match its `{placeholders}`. `python tools/mutate_i18n.py` proves each of those checks can fail.
- A date or a time is written with `toLocaleString(I18N.locale, ...)` (in strategy.js `dateLocale()`), never with `[]` or `undefined`, so it follows the reader's language.
- `python tools/check_i18n.py` also fails if `strings.json` lacks words for a step, error, abort, repair, entity or exception the Python code names for Home Assistant to translate.
- The test-only language `tools/i18n_test/xx.json` (never shipped: every value starts with `[xx]`) is what the checks draw the panel, dashboard and page in. Home Assistant only offers the languages it knows in the profile, so to see it in a test Home Assistant, copy it there as `www/i18n/de.json` (not in the repo), set the profile to Deutsch, and open a share link in a browser set to German (or Austrian German: `de-AT` uses `de`). The 13 words it has show as `[xx] ...`, the rest in English.
- Not in these files yet: see *What is not in these files yet*, above.
