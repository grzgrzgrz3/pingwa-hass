# HACS default-store submission — crib sheet

Prepared 2026-07-23 against the live docs at
<https://hacs.xyz/docs/publish/include/> and the `home-assistant/brands`
README. Two PRs are needed, both from the repo owner's account
(`grzgrzgrz3`) — HACS closes PRs submitted by non-owners.

Order: **brands PR first**, then the `hacs/default` PR (the default PR
reviewer checks the brand exists).

## Requirement checklist (state as of 2026-07-23)

| Requirement | State |
|---|---|
| Public GitHub repo, not archived | PASS |
| Repo description set | PASS ("Home Assistant integration for pingwa — two-way WhatsApp notifications...") |
| Issues enabled | PASS |
| Topics set | PASS (hacs, home-assistant, home-automation, integration, notifications, whatsapp) |
| At least one GitHub release (not a bare tag) | PASS (v0.1.0 … v0.4.0, latest v0.4.0) |
| `hacs.json` with at least `name` | PASS (`name`, `content_in_root`, `render_readme`, `homeassistant`) |
| `manifest.json` valid for hassfest | PASS (domain, name, codeowners, version, documentation, issue_tracker all set) |
| HACS Action in repo CI, passing without `ignore` | PASS (`.github/workflows/validate.yml`, job "HACS") |
| Hassfest action in repo CI, passing | PASS (job "Hassfest") |
| Brand: in-repo `custom_components/pingwa/brand/icon.png` | PASS (256x256 + 512x512 @2x) |
| Brand in `home-assistant/brands` | **PENDING — PR 1 below** |

Nothing left to flip on the GitHub side; both remaining steps are the PRs.

Reference green run on `main` (all three jobs pass; grab a FRESH run link at
submission time — see note below):

- Run: <https://github.com/grzgrzgrz3/pingwa-hass/actions/runs/29971723080>
- HACS job: <https://github.com/grzgrzgrz3/pingwa-hass/actions/runs/29971723080/job/89094953776>
- Hassfest job: <https://github.com/grzgrzgrz3/pingwa-hass/actions/runs/29971723080/job/89094953825>

## PR 1 — home-assistant/brands

Assets are staged in the assistant scratchpad
(`hacs-prep/custom_integrations/pingwa/`) and are byte-identical to the icons
this repo ships in `custom_components/pingwa/brand/` — you can copy from
either place.

1. Fork <https://github.com/home-assistant/brands>, branch from `master`
   (e.g. `add-pingwa`).
2. Add:
   - `custom_integrations/pingwa/icon.png` (256x256, RGBA, transparent)
   - `custom_integrations/pingwa/icon@2x.png` (512x512, RGBA, transparent)
3. Title: `Add pingwa icons`
4. Body draft (adapt to their PR template checkboxes):

   > Adds icons for the `pingwa` custom integration
   > (<https://github.com/grzgrzgrz3/pingwa-hass>) — WhatsApp notifications
   > and approve-from-phone for Home Assistant. Domain `pingwa` matches the
   > integration's `manifest.json`. Icons: 256x256 + 512x512 hDPI, PNG with
   > transparency, trimmed, original artwork (no HA branding).

## PR 2 — hacs/default

1. Fork <https://github.com/hacs/default>, branch from `master`.
2. Edit the file named `integration` (repo root): add the line
   `grzgrzgrz3/pingwa-hass` in **alphabetical order**.
3. Title: `Adds new integration: grzgrzgrz3/pingwa-hass`
4. Fill the PR template EXACTLY — HACS closes non-conforming PRs without
   notice. It requires:
   - checkbox: read the publishing docs;
   - checkboxes: HACS action + hassfest action added and passing with no
     ignored/disabled checks;
   - link to the current release:
     <https://github.com/grzgrzgrz3/pingwa-hass/releases/latest>
   - link to a successful HACS action run (no `ignore` set) and a successful
     hassfest run — use the job links above, or fresher ones from
     <https://github.com/grzgrzgrz3/pingwa-hass/actions> (the scheduled daily
     run keeps producing them; pick the newest green run so the links are
     recent at review time).
5. Body draft (goes in the template's description slot):

   > pingwa-hass adds two-way WhatsApp notifications to Home Assistant over
   > the official Meta Cloud API: a `notify.pingwa` entity, a `pingwa.ask`
   > service with reply buttons and response data, and a `pingwa_reply`
   > event. Works on LAN-only installs via polling; no public URL needed.
   > Repo: <https://github.com/grzgrzgrz3/pingwa-hass> — releases:
   > <https://github.com/grzgrzgrz3/pingwa-hass/releases>
6. **Do NOT request reviews** — auto-close. Do not open as draft. The queue
   runs months; track position at
   <https://github.com/hacs/default/pulls?q=is%3Apr+is%3Aopen+draft%3Afalse+sort%3Acreated-asc>.

## Notes

- Both the HACS Action and hassfest also run ON the `hacs/default` PR itself;
  they must be green there too. They validate the repo as it is at review
  time, so keep `main` releasable while the PR waits.
- New releases during the wait are fine (HACS installs the latest release
  once included).
