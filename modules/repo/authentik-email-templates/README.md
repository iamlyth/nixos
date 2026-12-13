# tatchi email templates

Branded email templates for Authentik, in the tatchi voice ("tatchi — our little world").
They replace the default Authentik wording and logo in the emails Authentik sends.

| Email sent by | Template to choose on the Email stage |
|---|---|
| Password reset | `email/tatchi-password-reset.html` |
| Invitation | `email/tatchi-invitation.html` |
| Account confirmation | `email/tatchi-account-confirmation.html` |
| Sign-in code | `email/tatchi-one-time-code.html` |
| Alert notification | `email/tatchi-event-notification.html` |

## How they are installed

`modules/repo/authentik.nix` copies this folder to
`/var/lib/authentik/custom-templates/` each time the Authentik service starts.
The Compose file mounts that folder into the Authentik server and worker.

## How to use them

In the Authentik admin interface, open each Email stage and choose the template from its
Template list (shown there as "Custom Template: email/tatchi-…"). Do this once for every stage
that sends email.

## Editing

- `tatchi/email-base.html` is the shared frame used by all five emails. It is not meant to be
  chosen on a stage, but it still appears in the Template list.
- The logo is embedded in the shared frame as a long line of text. Replace that line to change
  the logo; mail apps do not render SVG, so use a PNG.
- Each `.txt` file is the plain-text copy of the email with the same name. Keep the names in
  step with each other.
- To add or change a file, edit it here and rebuild the Authentik host. A file deleted from
  this folder is not removed from the host.
