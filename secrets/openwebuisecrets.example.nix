# secrets/openwebuisecrets.example.nix
# Copy this file to secrets/openwebuisecrets.nix and fill in real values.
# secrets/openwebuisecrets.nix is gitignored — it will NOT be committed
# to the public repo.
#
# The clientId and clientSecret come from the OIDC provider you create
# in Authentik Admin UI (Applications → Applications → New Application).
{
  # OIDC client ID — copy from the Authentik provider's "Client ID" field.
  clientId = "CHANGE_ME_client_id_from_authentik";

  # OIDC client secret — copy from the Authentik provider's "Client Secret" field.
  clientSecret = "CHANGE_ME_client_secret_from_authentik";
}
