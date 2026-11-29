# Security checklist

The app is built to be safe by default, but a few settings depend on how you run it.

## Settings in `.env`

| Setting | Why |
|---|---|
| `BASE_URL=https://…` | Links in emails, WhatsApp messages, QR labels and calendar feeds use it. Without it the app uses the address the browser sent, which someone could fake. |
| `SECURE_COOKIES=1` | When the app is reached over HTTPS (Cloudflare Tunnel, Tailscale HTTPS). Cookies are then only sent over HTTPS, and browsers are told to always use HTTPS. |
| `SECRET_KEY=` | Optional. Without it a key is created once and kept in the database, so it is also inside every backup. If you keep backups somewhere others can read, set your own long random value (`python -c "import secrets; print(secrets.token_hex(32))"`). Changing it logs everyone out. |
| `TRUST_PROXY=1` | The app reads the visitor's IP address (used for the login limit and the audit log) from the `X-Forwarded-For` header of one proxy in front of it, such as `cloudflared`. If nothing sits in front of the app and port 8000 is reachable from outside the church network, set `TRUST_PROXY=0`. |

## Network

- With Cloudflare Tunnel, `cloudflared` reaches the app over the internal Docker network, so port 8000 doesn't need to be open on the router. Never forward port 8000 to the internet directly; it's plain HTTP.
- Tailscale is the most private option: only people you invite can reach the app at all.

## Backups

A backup contains the whole database: password hashes, everyone's email and phone number, calendar links, and the generated secret key. Keep the USB drive or cloud folder private.

## People and passwords

- New people and password resets get a one-time password and must choose their own (at least 10 characters) before they can do anything.
- After 10 wrong passwords in 15 minutes, logins for that username and IP address are paused for 15 minutes.
- Changing someone's role or deactivating them ends their sessions on every device.
- Give **Administrator** to as few people as possible. Managers can do the day-to-day work.

## Sound technician bookings

A technician's own bookings for an event they accepted are approved without a manager, but only from the day before the event to the day after it, only while they are still a sound technician, and only if nothing clashes. Anything else waits for a manager.

## Exports

CSV exports of the inventory, events and assets put an apostrophe in front of text that starts with `=`, `+`, `-` or `@`, so spreadsheet programs show it as text instead of running it as a formula. Importing the file again removes the apostrophe.

The audit log CSV is the exact record (it must match the fingerprints), so it is not changed this way. Open it with **Data → From Text/CSV** in Excel, or use the Excel annual audit export, which is safe to open directly.

## Imports and photos

- Import files can be up to 10 MB and 5000 rows. Excel files that would unpack into more than 200 MB are refused.
- Photos are checked to be real images, re-saved as JPEG without location data, and refused above 60 megapixels.

## Reporting a problem

Please report security problems privately to the repository owner rather than in a public issue.
