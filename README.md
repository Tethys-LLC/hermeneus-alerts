# Hermeneus alerts

A plugin for Hermes agent servers. It sends an encrypted alert to your phone when a bot replies, asks a question, waits for your approval or had to stop. The alert for a reply is the reply itself. While a chat runs it also keeps the card on your lock screen up to date (the Live Activity). The Hermeneus app also uses it for pairing, restarting the dashboard, a few git actions and provider limits.

## How an alert travels

Your server seals the alert's text with a key that only the server and your phone hold. It posts the sealed text to a sender, which is a web service that hands it to Apple. Your phone opens it.

The sender cannot read the title, your message, the reply, the question, the command, the bot name or the profile name.

The sender can see:

- the kind of alert (reply, approval, question or failure)
- the chat id, as Hermes made it, in the clear
- ids that let it group and de-duplicate alerts
- whether the chat came from the app, the web UI or somewhere else, and whether it was a subagent
- the time, and roughly how long the sealed text is
- your install key, which names your server to it, and your server's network address

The card on your lock screen is not sealed, because iOS itself draws it. So nothing worth sealing is sent for it, only:

- the card's address from Apple, a new one for each card
- whether the run goes on, waits for your approval, asks something or has ended
- when the run began and how many steps it has taken

The words on the card, such as the bot's name and the chat's title, are already on your phone and stay there.

## Before you install

- Anyone who can sign in to your Hermes dashboard can read both keys from the pairing route.
- The install key is all it takes to send alerts in your server's name. Treat the key folder like a password file.
- Once your phone opens an alert, its text can show on the lock screen. Turn off notification previews on the phone if that matters.
- Approval commands pass through Hermes's secret redaction first. You will see masked commands, and a redactor can still miss a secret.
- Alerts are not stored on disk. The addresses of cards on your lock screen are, with the chat they belong to, in `plugin-data/hermeneus-alerts/cards.json`, readable by your user only. Each goes when its run ends, some minutes after the process that ran it died, and after twelve hours at most. If Hermes is not running by then, it goes when Hermes starts again.
- A card is good for ten minutes after the last word from your server. If Hermes is killed, or your server loses its line, the card loses its words after that time. If Hermes is killed or restarted from the app, queued alerts are lost.
- Installing in one profile also covers profiles in the same Hermes process that have no copy of their own. To leave a profile out, add `hermeneus-alerts` to `plugins.disabled` in that profile's `config.yaml`.
- The dashboard routes can restart the dashboard and run `git fetch`, `git pull` and new-branch commands on folders on your server.

## Install

You need Hermes 0.21.2 or later, Python 3.10 or later and the `cryptography` package (42 or later).

```
hermes plugins install https://github.com/Tethys-LLC/hermeneus-alerts.git/plugin
hermes plugins enable hermeneus-alerts
```

Then put your sender's address in `~/.hermes/.env` and restart Hermes:

```
HERMENEUS_ALERTS_URL=https://alerts.hermeneusapp.com
```

That is the sender the Hermeneus app from the App Store uses.

The address must start with `https://`. Plain `http://` is accepted only for this machine (`127.0.0.1`, `localhost`, `::1`). It cannot contain a user name, password, query or fragment.

After an upgrade, restart Hermes. The copy already loaded keeps running until you do.

## Settings

Scheduled tasks and kanban workers only alert when they fail. To change that, set this in `config.yaml`:

```yaml
plugins:
  entries:
    hermeneus-alerts:
      settings:
        notify_cron: "all"      # "off", "errors" or "all"
        notify_kanban: "off"
```

Keep the quotes. These settings come from the profile where the plugin is installed and apply to every profile it serves.

Chats on platforms that already notify you, such as Telegram or Slack, get no alert.

## Turn it off

- `hermes plugins disable hermeneus-alerts`, then restart Hermes.
- Or remove `HERMENEUS_ALERTS_URL` from your `.env` file and environment, then restart Hermes.

To unpair every phone, for example after a key leaks, delete `plugin-data/hermeneus-alerts/` in your Hermes home. New keys are made the next time they are needed. Removing or reinstalling the plugin leaves the keys in place.

## Run your own sender

Point `HERMENEUS_ALERTS_URL` at your own service. It receives `POST /notify` with `Authorization: Bearer <install key>` and a JSON body with these fields: `v`, `kind`, `event_id`, `thread_id`, `collapse_id`, `session_id`, `source`, `is_subagent`, `sent_at` and `sealed`. Any 2xx answer means done. The plugin retries 5xx answers and network errors, and retries 429 only for approvals and questions. It never follows a redirect.

For the card on the lock screen it receives `POST /cards` with the same header and the fields `v`, `card_token`, `environment`, `state` (`going`, `approval`, `question` or `ended`), `steps` and `started_at`. Answer 410 when Apple says the card is gone, 409 when this server has had enough for today (only the end is sent after that), 429 to be left alone for a while. A sender that answers 404 is taken as one that cannot do this, and the phone then takes its card away when you leave the app.

Your sender should ignore an `event_id` it has seen in the last ten minutes.

This repository does not contain a sender. Apple also only accepts pushes signed with a key belonging to the app's developer, so your own sender can only reach an app you build and sign yourself.

## Tests

```
python -m venv .venv
.venv/bin/pip install cryptography pytest fastapi httpx
.venv/bin/python -m pytest
```

No Hermes install is needed. Set `HERMES_SRC` to a Hermes checkout to also compare the silence rules with Hermes's own.

## License

MIT, see `LICENSE`.
