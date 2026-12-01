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
}
