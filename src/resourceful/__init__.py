"""Things AI agents can't do on their own."""

import truststore

# Use the operating system's certificates. Cloud containers often sit behind a proxy whose
# certificate is only installed there, and MCP clients don't pass SSL_CERT_FILE along.
truststore.inject_into_ssl()
