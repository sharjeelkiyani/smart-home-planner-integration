# SSmartTec Smart Home Planner for Home Assistant

Connects this Home Assistant to the **SSmartTec Smart Home Planner**, so the installer can send the home's design
straight in – rooms and floors, dashboards (incl. the premium wall-panel, tablet and phone screens), automations,
scenes, scripts, irrigation, energy and voice settings – and match the planned devices to the real ones.

Home Assistant only ever connects **out** to the planner, so it works at the customer's home with no public
address, access token, port forward or VPN.

## Install

**Home Assistant 2026.11 or newer (Marketplace)**: **Marketplace → Add from a GitHub link** →
`sharjeelkiyani/smart-home-planner-integration` → **Add**, install **SSmartTec Smart Home Planner**, restart.

**Older versions with HACS:** HACS → ⋮ → Custom repositories → this repository, type *Integration*.

**By hand:** copy `custom_components/ssmarttec_planner` into `config/custom_components/` and restart.

## Pair with an order

1. **Settings → Devices & services → Add integration → SSmartTec Smart Home Planner** → **Submit**
   (the planner address is filled in). Home Assistant shows a **6-digit code**.
2. In the planner, open the order → **Home Assistant** tab → type the code → **Connect**.
3. Home Assistant finishes by itself in a few seconds. The order's **Send to Home Assistant**, **Match devices**
   and **Import** now work through this integration.

More orders for the same home: in the order's Home Assistant tab pick it under *or one already connected*.

## What it can do – and what it can't

The planner's calls run as a system user, **SSmartTec Smart Home Planner** (administrators), and only these kinds
of call are carried; anything else is refused:

| Allowed | For |
|---|---|
| Areas, floors, labels, device / entity registry | rooms, putting devices in their room |
| Dashboards, dashboard resources, themes | the dashboards and premium screens |
| Automations, scenes, scripts (+ reload) | the design's automations, scenes and scripts |
| Helpers (toggle, number, text, select), integration set-up flows | pretend devices on test homes, light groups, Downloader |
| Energy, backups, voice exposure, Marketplace add-ons | the matching parts of *Send to Home Assistant* |

It can't sign in as a person, change other users, run shell commands or restart Home Assistant. The only user
changes it carries are the household phone logins and the one SSmartTec support login described below.

**Disconnect:** remove the integration here (its system user goes too), or an admin presses *Remove this Home
Assistant* in the planner – Home Assistant then asks to pair again.

## What your installer sees (command center)

So your installer can look after the system, the integration sends the planner:

- **Every 5 minutes, a health report:** Home Assistant version, updates waiting, flat batteries (name and %),
  how many devices stopped answering (and their names), cameras that are down, the last automatic backup, free disk
  space, the Zigbee bridge state, and the alarm panel's state (armed / disarmed).
- **Straight away, safety events:** smoke, carbon monoxide, gas, a water leak, the alarm being triggered, and storm
  mode switched on, and when each one clears.

It never sends camera pictures, who is home, locations, or what lights and other devices are doing. Your own alerts
still come from your Home Assistant to your phone; this only tells your installer's on-call team.

## The sensor

**Planner connection** – *Online*, *Offline*, *Connecting* or *Needs pairing again*; attributes list the orders
that use this Home Assistant and when the planner last changed something.

## The household's phones (0.4.0)

- **One action for every household phone:** `ssmarttec_planner.notify_household` (message, title, data) sends to every
  Home Assistant Companion app logged in as a person of this home. The planner's automations use it, so nobody types
  phone names – a new or replaced phone gets alerts as soon as it logs in. With no phone yet it becomes a Home
  Assistant notification.
- **Phone logins from the planner:** the order's *Phone logins & cards* page makes each household person a normal
  (non-administrator) login plus their person entry, and prints a card with the app QR codes, address, login and a
  one-time password. The planner can reset the password only of logins it made, and never stores passwords.

## 0.6.3
Fixes the version this integration reports to the planner (0.6.2 still said 0.6.1). Nothing else changed.

## Shared wall tablets (0.6.2)
The planner can make a login for a family tablet on the wall (kitchen, hall…): login name `tablet…`, a normal user
(never an administrator, not a person – no phone alerts), **usable only inside the home network**, with an optional
end date that this integration checks every hour by itself (past the date the login is switched off). The planner can
change its end date, password and on / off, and remove it – only for tablet logins it made.

The integration also loads the planner's wall-tablet script (`/local/ssmarttec/sst-wall.js`, sent with the Premium
dashboards) on every Home Assistant page through a tiny loader, so a tablet login stays on its own dashboard wherever
it opens. Homes without that script are not affected. This is a screen lock for a shared screen, not a permission
system: Home Assistant can't limit what a normal login may control.

## Install updates from the command center (0.6.1)
Two new jobs for the planner's command center: `update_install` starts `update.install` for one `update.*` entity that
has an update waiting (with Home Assistant's own backup first where the update offers one) and returns at once –
firmware can take many minutes – and `update_status` reports each started install (installing / done / failed + error).
Nothing else is added to what the integration carries.

## Zigbee2MQTT names and the SSmartTec support login (0.6.0)

- **Zigbee2MQTT names, read only:** the planner can read each bridge's device list (address, name, model) from the
  retained `<base>/bridge/devices` messages, so a device whose Zigbee2MQTT name differs from the plan is spotted. The
  plan's name wins: the fix goes out through the same single rename message as before (`z2m_rename`).
- **Phone logins with a chosen name:** a household login may now use the login name the person asks for (3–40
  letters, digits, `.`, `_` or `-`).
- **SSmartTec support login:** the planner can make ONE administrator login per home for the installer. Its login
  name always starts with `ssmarttec`, it gets no person entry (nobody living here), and the planner can only reset
  that one's password. Remove it in *Settings → People → Users* at any time.
