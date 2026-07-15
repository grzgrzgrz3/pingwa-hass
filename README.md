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

## Requirements — read this first

- **Home Assistant 2024.12.0 or newer.**

pingwa delivers replies to Home Assistant over an **outbound webhook**, so your
Home Assistant instance **must be reachable from the public internet over
HTTPS**. In practice that means one of:

- **Home Assistant Cloud (Nabu Casa)** — easiest, works out of the box, or
- **A reverse proxy** (e.g. Nginx / Caddy / Cloudflare Tunnel) that terminates
  HTTPS and forwards to Home Assistant.

An internal-only address such as `http://homeassistant.local:8123` **will not
work** — pingwa rejects non-public, non-HTTPS webhook URLs. If setup fails with
a "webhook rejected" error, this is why.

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
3. Paste your API key. The integration will:
   - validate the key,
   - generate a Home Assistant webhook URL,
   - register that URL with pingwa.
4. If you see a "webhook rejected" error, make sure your Home Assistant is
   publicly reachable over HTTPS (see [Requirements](#requirements--read-this-first)).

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
| `window_open` | whether the 24h WhatsApp session window is open |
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

- **Auto-deactivated subscriptions are silent.** If deliveries to your Home
  Assistant fail repeatedly (e.g. your public URL breaks), pingwa retries with
  backoff and eventually deactivates the webhook subscription. Home Assistant
  currently gets no signal when that happens — no repair issue is raised yet.
  If replies stop arriving, check your public URL and re-add the integration.
- **Reply latency depends on webhook reachability.** Replies travel
  pingwa → your public HTTPS endpoint → Home Assistant; a slow proxy or tunnel
  adds latency to every `pingwa_reply` event.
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
