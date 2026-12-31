# pingwa for Home Assistant

WhatsApp notifications and approve-from-phone for Home Assistant, powered by
[pingwa](https://pingwa.dev).

This custom integration lets Home Assistant automations receive **replies from
WhatsApp** as HA events. You send a WhatsApp message via pingwa; when the user
replies (text or a tapped button), pingwa delivers it to Home Assistant, which
fires a `pingwa_reply` event you can trigger automations on.

It also provides:

- a **`notify.pingwa` entity** — send WhatsApp messages with
  `notify.send_message`, and **`notify.pingwa_team`** to reach your whole
  household (see [Send to your household](#send-to-your-household)),
- a **`pingwa.ask` service** — send a question (optionally with up to 3
  buttons), wait for the answer, and get it back as service response data,
- **buttons in WhatsApp** — you, or a guest you invite, tap a button and Home
  Assistant runs a script, for example to open the front door. You create the
  button and invite the guest in the integration's **Configure** screen (see
  [Buttons and guests](#buttons-and-guests-whatsapp-as-a-remote-control)).

## Requirements

- **Home Assistant 2025.6.0 or newer.**

**No public URL required.** The integration receives WhatsApp replies using one
of two transports, picked automatically at setup:

- **Polling** (default fallback) — Home Assistant long-polls pingwa for replies.
  This works on **any** Home Assistant, including a LAN-only instance with no
  Nabu Casa, reverse proxy, or tunnel. No inbound connectivity needed.
- **Webhook** (used automatically when a public HTTPS URL is available) — pingwa
  pushes replies to a Home Assistant webhook. Lower latency and lower load, so
  it is preferred when Home Assistant is publicly reachable over HTTPS
  (e.g. Home Assistant Cloud / Nabu Casa, or an HTTPS reverse proxy).

You can switch transports any time via the integration's **Reconfigure** menu.

## Install via HACS

[![Open your Home Assistant instance and open the pingwa repository inside HACS.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=grzgrzgrz3&repository=pingwa-hass&category=integration)

1. In HACS, search for **pingwa (WhatsApp)** and install it.
2. Restart Home Assistant.

If HACS does not find it, add it as a custom repository first: in HACS, open
the three-dot menu → **Custom repositories**, add
`https://github.com/grzgrzgrz3/pingwa-hass` with category **Integration**,
then search again.

## Setup

1. Get a pingwa API key (starts with `pw_`) at
   [pingwa.dev](https://pingwa.dev/ha).
2. In Home Assistant go to **Settings → Devices & Services → Add Integration**
   and search for **pingwa**.
3. Connect on WhatsApp (or paste an existing API key). The integration then
   picks a transport automatically:
   - if Home Assistant has a public HTTPS URL, it registers a **webhook** with
     pingwa (lower latency);
   - otherwise it uses **polling**, which needs no public URL and works on a
     LAN-only Home Assistant.

The last screen shows how many messages you get a month and what more would
cost; you don't have to choose anything.

To force a particular transport, use **Settings → Devices & Services → pingwa →
Reconfigure** and choose "Use a public webhook" or "Use polling".

Only one pingwa account can be connected per Home Assistant instance.

## When pingwa rejects the API key

If you delete or rotate the key in the pingwa panel, Home Assistant asks you
to authenticate pingwa again: look for the pingwa card at the top of
**Settings → Devices & Services**. Open it and either paste a new key or sign
in to pingwa again. Home Assistant
refuses a key of a different pingwa account. Your transport, webhook and
options stay as they are.

## Sending messages: the `notify.pingwa` entity

The integration creates a `notify.pingwa` entity. Send a WhatsApp message with
the standard `notify.send_message` service:

```yaml
action:
  - service: notify.send_message
    target:
      entity_id: notify.pingwa
    data:
      message: "Washing machine finished."
```

## Asking questions: the `pingwa.ask` service

`pingwa.ask` sends a question and can wait for the answer (supports service
response data). Fields: `text` (required), `buttons` (optional, up to 3
labels), `timeout` (optional, seconds: 60 by default, 90 at most), `to` (optional: `me`, `team` or
member names, see below).

```yaml
action:
  - service: pingwa.ask
    data:
      text: "Gate left open — close it?"
      buttons: ["Close it", "Leave it"]
      timeout: 90
    response_variable: answer
  - if:
      - condition: template
        value_template: "{{ answer.answered and answer.reply.button_id == 'b0' }}"
    then:
      - service: cover.close_cover
        target:
          entity_id: cover.gate
```

Button ids are positional: `b0` is the first button in your `buttons` list,
`b1` the second, `b2` the third.

When nobody answers within the timeout the service returns
`{"answered": false}` instead of failing. pingwa waits 90 seconds at most: a
longer `timeout` is cut to 90. The question stays open, and a later answer still
arrives as a [`pingwa_reply` event](#the-pingwa_reply-event).

## Send to your household

On a pingwa **Team** plan, one Home Assistant can send to everyone in your
pingwa team, not only to your own phone. Invite people from the pingwa panel
([pingwa.dev/app](https://pingwa.dev/app)). The people you invite need only
WhatsApp: no Home Assistant login and no pingwa app.

Home Assistant can stay LAN-only. It only makes outbound HTTPS calls to pingwa:
no port forwarding, no Nabu Casa, no public URL.

There are three ways to choose who gets a message:

- **`notify.pingwa_team`** always sends to the team: you plus every active
  member.

  ```yaml
  action:
    - service: notify.send_message
      target:
        entity_id: notify.pingwa_team
      data:
        message: "Water leak under the sink."
  ```

- **`notify.pingwa`** sends to your own phone, unless you change it under
  **Settings → Devices & Services → pingwa → Configure → Who notify.pingwa
  sends to**. Type `me`, `team`, or member names separated by commas (for
  example `me, Member B`).
- **`pingwa.ask`** takes a `to` field per call: `me` (default), `team`, or a
  list of member names or ids (up to 25).

  ```yaml
  action:
    - service: pingwa.ask
      data:
        text: "Front door is unlocked. Lock it?"
        buttons: ["Lock it", "Leave it"]
        to: team
      response_variable: answer
  ```

  The first person who answers decides. A team question also returns
  `group_id`, `recipients` and `skipped`.

A member who sent `stop` on WhatsApp is skipped: Home Assistant logs a warning
that names who was skipped and why. When nobody in the list can get the
message, nothing is sent or counted: `notify` logs a warning and `pingwa.ask`
returns `{"answered": false, "delivered": false, "skipped": [...]}`.

## The `pingwa_reply` event

When a WhatsApp reply arrives, the integration fires an HA event named
`pingwa_reply` with this data:

| Field | Description |
|---|---|
| `message_id` | pingwa id of the reply |
| `body` | text the user sent |
| `button_id` | id of the tapped button, if any |
| `reply_to_message_id` | the outbound message being replied to |
| `window_open` | whether the 24h WhatsApp session window is open (webhook transport only; `null` in poll mode) |
| `created_at` | timestamp of the reply |

### Example automation

```yaml
automation:
  - alias: "React to pingwa WhatsApp reply"
    trigger:
      - platform: event
        event_type: pingwa_reply
    action:
      - service: system_log.write
        data:
          level: info
          message: "pingwa reply: {{ trigger.event.data.body }}"
      # Example: act on a specific button tap (b0 = first button)
      - if:
          - condition: template
            value_template: "{{ trigger.event.data.button_id == 'b0' }}"
        then:
          - service: switch.turn_on
            target:
              entity_id: switch.garage_door
```

## Buttons and guests: WhatsApp as a remote control

Write `menu` to pingwa on WhatsApp and tap a button: Home Assistant runs your
script. Team members and guests you invite can tap your buttons too.

### Create a button

1. Make a script that does the work, for example one that unlocks the front
   door (**Settings → Automations & Scenes → Scripts**).
2. Open **Settings → Devices & Services → pingwa → Configure → Create a
   button**.
3. Enter the button's name (1 to 20 characters) and choose the script. With
   **Confirm first** on, pingwa asks Yes or Cancel before it runs the button.
   **Message after a tap** is optional: leave it empty and the person who taps
   reads "Done" and the button's name.
4. Write `menu` to pingwa on WhatsApp and tap the button.

The script gets the variables `action` (the button's name), `action_id`,
`actor_name`, `actor_role` (`owner`, `member` or `guest`) and `run_id`. It
starts once per tap.

If the script no longer exists or is unavailable, the person who tapped reads
"Could not run" and the button's name, and Home Assistant logs an error. A
script that starts and then fails (for example, the lock is offline) still
answers "Done": have the script send a message if they must know.

The script is optional. Each tap also fires the
[`pingwa_action` event](#the-pingwa_action-event), which an automation can use.

### Invite a guest

1. Open **Settings → Devices & Services → pingwa → Configure → Invite a
   guest**.
2. Enter the guest's name, choose the buttons they may tap, and set how many
   days the access lasts.
3. Copy the link on the last screen and send it to the guest. pingwa shows it
   only once. The invite works once and for 7 days.

The guest opens the link in their own WhatsApp and sends the message that is
already written. They see only the buttons you chose, and never your messages.
Your pingwa plan limits the number of buttons and guests and the days of access.

### In YAML: `pingwa.create_action`

pingwa's API calls a button an **action**, and so do the services and the event.

```yaml
action:
  - action: pingwa.create_action
    data:
      label: "Garage door"        # the button's text, 1–20 characters
      confirm: true               # optional: ask "Run Garage door? Yes / Cancel"
      reply_ok: "Opening the garage door"  # optional: what the tapper hears
    response_variable: created    # {action_id, label, delivery, target_url}
```

What the integration does with it depends on the transport:

- **Webhook transport** — the action's `target_url` is this integration's own
  webhook on Home Assistant's external URL (the same webhook replies arrive on).
  If Home Assistant has no external URL, the service says so: set one under
  **Settings → System → Network** (or enable Home Assistant Cloud), or switch to
  polling and create the action again.
- **Polling transport** (LAN-only, no public URL) — the action is created
  without a `target_url`, so pingwa keeps each tap for a listener, and the
  integration's listener is switched on: it long-polls pingwa for taps
  (`GET /v1/actions/events`), fires the event and answers the tap.

The action's signing secret, which pingwa shows only once, is stored in the
config entry and never returned by the service.

**Where its taps go later.** Home Assistant answers `200` even for a webhook
nobody handles, so a push action left pointing at a dead webhook would tell the
tapper "Done" with nothing happening. The integration therefore keeps the
actions it created (not ones you pasted) pointed at a live path, with
`PATCH /v1/actions/{id}` (the secret stays; you can undo it in the pingwa panel):

- **Integration removed:** each push action is made pull-only (no
  `target_url`): a tap is then told nobody was listening. If pingwa cannot be
  reached, the log names the actions to fix by hand.
- **Switched to polling** (Reconfigure): the same, and **Receive actions by
  polling** is switched on, so the actions keep working.
- **External URL changed:** at start-up, an action whose `target_url` is not
  the current webhook URL is pointed at it. If pingwa refuses the new URL, a
  repair issue names the actions and how to fix them.

A restart or reload changes nothing on pingwa.

**An action you made elsewhere** (curl, the pingwa panel): point its
`target_url` at this integration's webhook (shown in the options form), then
open **Settings → Devices & Services → pingwa → Configure → Add the secret of an
action made elsewhere** and paste its id and `whsec_…` secret. Without the
secret, its deliveries are refused. For an action with no `target_url`, turn on
**Configure → Receive actions by polling** instead.

### The `pingwa_action` event

| Field | Description |
|---|---|
| `action_id` | pingwa id of the action |
| `action` | the action's label |
| `actor` | who tapped: `{"name": …, "role": …}` |
| `role` | `owner`, `member` or `guest` (same as `actor.role`) |
| `run_id` | id of this tap; the event fires once per `run_id` |
| `triggered_at` | when it was tapped (ISO 8601) |
| `context` | only for a tap on an alert's button: `{"message_id", "ref"}` |

The event never carries a phone number. The answer to pingwa is an empty
`200`, so whoever tapped hears the action's `reply_ok` (or "Done"). When the
button's own script is gone, the answer is a `503` (polling: `ok: false`) and
they read "Could not run" instead. The event fires in both cases.

How a tap is checked before the event fires:

- **Webhook:** the body must be signed (`X-Pingwa-Signature`) with the secret
  of the action it names. A body no known secret signs gets a `401`. A
  `triggered_at` more than 5 minutes old (or ahead) is refused as a replay. The
  event fires inside the webhook handler, before it answers.
- **Polling:** taps come over the authenticated API with the integration's own
  key.

If Home Assistant's clock is more than 5 minutes off, every signed tap is
refused as a replay. The log then states the skew in seconds (at most once an
hour) and a repair issue says "Home Assistant clock is off by N s; pingwa action
taps are refused". Turn on network time sync (NTP) on the host. The issue clears
at the next tap that arrives on time.

#### Security notes

- `pingwa.create_action`, `pingwa.create_guest` and `pingwa.remove_guest` are
  admin-only services: they mint action secrets and invite people.
- Every id that goes into an API path (guest, run, webhook, action) must look
  like a pingwa id (`[A-Za-z0-9_-]{1,64}`). Anything else, such as
  `../actions/x`, is refused before a request is sent.
- Replay after a restart is a known, accepted gap. The once-per-`run_id`
  memory is kept in memory only, so a signed delivery replayed within its
  5-minute window right after a restart would fire once more. Capturing a
  delivery to replay needs a break of the TLS connection to Home Assistant.

```yaml
automation:
  - alias: "Garage door from WhatsApp"
    triggers:
      - trigger: event
        event_type: pingwa_action
        event_data:
          action_id: "a1b2c3d4"
    actions:
      - action: cover.open_cover
        target:
          entity_id: cover.garage_door
      - action: system_log.write
        data:
          message: "Garage opened by {{ trigger.event.data.actor.name }} ({{ trigger.event.data.role }})"
```

### Blueprint: run a script when a pingwa action is tapped

For actions made in YAML or elsewhere. A button made with **Create a button**
runs its script by itself: do not use the blueprint for it too, or the script
runs twice.

[`blueprints/automation/pingwa/run_script_on_action.yaml`](blueprints/automation/pingwa/run_script_on_action.yaml)
asks for an action id and a script, and runs the script on every tap of that
action. The script gets the variables `action`, `action_id`, `actor_name`,
`actor_role` and `run_id`.

[![Import the blueprint](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Fgrzgrzgrz3%2Fpingwa-hass%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Fpingwa%2Frun_script_on_action.yaml)

Or **Settings → Automations & Scenes → Blueprints → Import blueprint** and paste
`https://github.com/grzgrzgrz3/pingwa-hass/blob/main/blueprints/automation/pingwa/run_script_on_action.yaml`.

### Guests in YAML: `pingwa.create_guest` and `pingwa.remove_guest`

Create a guest at check-in and remove them at check-out,
for example from a calendar automation:

```yaml
action:
  - action: pingwa.create_guest
    data:
      name: "Anna"
      actions: ["a1b2c3d4"]       # action ids
      days: 3                     # or expires_at: "2026-12-01 18:00:00"
      hours:                      # optional, as pingwa takes it
        days: [1, 2, 3, 4, 5]     # 1 = Monday
        from: "08:00"
        to: "16:00"
        timezone: "Europe/Warsaw"
    response_variable: guest      # {guest_id, link, guest}
  - action: notify.send_message
    target:
      entity_id: notify.pingwa
    data:
      message: "Invite for Anna: {{ guest.link }}"
```

Send the guest the `link`: it opens WhatsApp with their `join guest-…` message
ready to send. Without `days` or `expires_at`, pingwa's default length applies.
Remove a guest with `pingwa.remove_guest` and `guest_id: "{{ guest.guest_id }}"`.

Both services are admin-only. They use the integration's API key, which needs
the `manage` scope and must belong to the account's main number. Keys from "Sign in to pingwa" have
full access. If a key lacks the scope, the service says how to replace it
(**Reconfigure → Change the pingwa API key**).

## When you hit the monthly limit

Past your number's monthly messages, pingwa refuses sends until the 1st of next
month (UTC). `notify.pingwa` and `pingwa.ask` then fail with that reason, so
the automation knows nothing was sent (add `continue_on_error: true` to the
step to go on anyway).
The integration then also shows two things:

- **A repair issue**, "pingwa monthly limit reached" (**Settings → System →
  Repairs**). It names the cheapest way to keep sending (a prepaid pack or a
  higher plan, with its price). **Learn more** opens pingwa's payment page for
  it on Stripe, with no pingwa login. On an older pingwa server without such a
  link, it opens the pingwa panel. The issue goes away at the next send that goes
  through, when the plan changes or pack messages appear (the status is read
  every 10 minutes), or when the integration unloads.
- **An Upgrade button** on the pingwa device. A button cannot open a browser
  on your phone or computer: Home Assistant runs the press on the server. So a
  press creates a notification (the bell in the sidebar) that lists the offers,
  cheapest first, each with a **Pay** link, plus a link to the pingwa panel. A
  second press replaces it. The button is unavailable when pingwa offers
  nothing to buy with a link (a top plan, billing off, an older server).

Payment happens on Stripe. Nothing is bought automatically: the integration
only shows links. The links are payment links for your number, so the
diagnostics download redacts them.

## Known limitations

- **One pull listener per number.** pingwa hands each tap of an action with no
  `target_url` to a single listener. Leave **Receive actions by polling** off if
  `pingwa listen` (or another Home Assistant) already listens for the same
  number. It is off unless you turn it on or create an action on a polling
  install.

- **Webhook transport: auto-deactivated subscriptions are silent.** If
  deliveries to your Home Assistant fail repeatedly (e.g. your public URL
  breaks), pingwa retries with backoff and eventually deactivates the webhook
  subscription. Home Assistant currently gets no signal when that happens — no
  repair issue is raised yet. If replies stop arriving, check your public URL,
  or switch to the polling transport via Reconfigure.
- **Reply latency depends on the transport.** With the webhook transport,
  replies travel pingwa → your public HTTPS endpoint → Home Assistant; a slow
  proxy or tunnel adds latency. With polling, latency is bounded by the
  long-poll cycle (typically a few seconds).
- **`window_open` is webhook-only.** The polling transport does not carry the
  WhatsApp-window flag on the `pingwa_reply` event; it is `null` in poll mode.
- **Single account.** Only one pingwa account can be connected per Home
  Assistant instance.

## Links

- pingwa: <https://pingwa.dev/ha>
- Issues: <https://github.com/grzgrzgrz3/pingwa-hass/issues>

## Support this project

pingwa's free tier is genuinely free — notifications go out over a shared
WhatsApp number that pingwa pays for and keeps healthy. If this integration
saves you a trip to the basement, consider buying a coffee: it keeps the shared
number's lights on and the project moving.

- ☕ [Sponsor on GitHub](https://github.com/sponsors/grzgrzgrz3)

Sponsoring is entirely optional and unlocks nothing — the free tier stays free.

## License

MIT — see [LICENSE](LICENSE).
