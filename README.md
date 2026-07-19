# pingwa for Home Assistant

WhatsApp notifications and approve-from-phone for Home Assistant, powered by
[pingwa](https://pingwa.dev).

This custom integration lets Home Assistant automations receive **replies from
WhatsApp** as HA events. You send a WhatsApp message via pingwa; when the user
replies (text or a tapped button), pingwa delivers it to Home Assistant, which
fires a `pingwa_reply` event you can trigger automations on.

It also provides:

- a **`notify.pingwa` entity** — send WhatsApp messages with
  `notify.send_message`,
- a **`pingwa.ask` service** — send a question (optionally with up to 3
  buttons), wait for the answer, and get it back as service response data.

## Requirements

- **Home Assistant 2024.12.0 or newer.**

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

## Install via HACS (custom repository)

1. In HACS, open the three-dot menu → **Custom repositories**.
2. Add `https://github.com/grzgrzgrz3/pingwa-hass` with category
   **Integration**.
3. Search for **pingwa (WhatsApp)** in HACS and install it.
4. Restart Home Assistant.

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

To force a particular transport, use **Settings → Devices & Services → pingwa →
Reconfigure** and choose "Use a public webhook" or "Use polling".

Only one pingwa account can be connected per Home Assistant instance.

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
labels), `timeout` (optional, seconds).

```yaml
action:
  - service: pingwa.ask
    data:
      text: "Gate left open — close it?"
      buttons: ["Close it", "Leave it"]
      timeout: 300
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
`{"answered": false}` instead of failing.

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

## Known limitations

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
