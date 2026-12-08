# secrets/authentiksecrets.example.nix
# Copy this file to secrets/authentiksecrets.nix and fill in real values.
# secrets/authentiksecrets.nix is gitignored — it will NOT be committed
# to the public repo.
{
  # Authentik secret key for token signing.
  # Generate with: openssl rand -hex 64
  secretKey = "CHANGE_ME_generate_with_openssl_rand_hex_64";

  # Password for the 'authentik' PostgreSQL user.
  postgresPassword = "CHANGE_ME_strong_db_password";

  # SMTP settings for Purelymail (all in secrets — not in public repo).
  # Create an app password in the Account Admin Portal → Users → App Passwords.
  emailHost = "CHANGE_ME_smtp_provider_hostname";
  emailUsername = "CHANGE_ME_your_purelymail_email_address";
  emailPassword = "CHANGE_ME_purelymail_app_password";
  emailFrom = "CHANGE_ME_sender_email_address";
}
