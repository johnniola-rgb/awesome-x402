#!/usr/bin/env bash
# Self-signed TLS certificate for the case computer. Browsers only give
# web pages GPS and compass access over HTTPS, so the tablet needs this.
# Usage: scripts/make_cert.sh [hostname-or-ip ...]   (default: 10.42.0.1 localhost)
set -euo pipefail
mkdir -p certs
NAMES=("${@:-10.42.0.1}" localhost)
SAN=""
for n in "${NAMES[@]}"; do
  if [[ $n =~ ^[0-9.]+$ ]]; then SAN+="IP:$n,"; else SAN+="DNS:$n,"; fi
done
openssl req -x509 -newkey rsa:2048 -nodes -days 825 \
  -keyout certs/key.pem -out certs/cert.pem -subj "/CN=drone-locator" \
  -addext "subjectAltName=${SAN%,}"
chmod 600 certs/key.pem
echo "wrote certs/cert.pem and certs/key.pem for: ${NAMES[*]}"
