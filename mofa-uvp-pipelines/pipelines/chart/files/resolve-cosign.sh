# Resolve the client already packaged in the signing image before using its CLI service.
cosign_local=$(command -v cosign || true)
cosign_asset=''
if [ -n "$cosign_local" ]; then
  cp "$cosign_local" "$COSIGN_PATH"
  echo 'Using cosign executable from the signing image.'
else
  if command -v find >/dev/null 2>&1; then
    old_ifs=$IFS
    IFS=:
    for asset_root in ${COSIGN_ASSET_ROOTS:-/opt/app-root:/var/www:/usr/share:/usr/local/share}; do
      [ -d "$asset_root" ] || continue
      cosign_asset=$(find "$asset_root" -type f \( -name cosign-amd64.gz -o -name cosign-amd64 -o -name cosign \) -print 2>/dev/null | head -n 1) || true
      [ -z "$cosign_asset" ] || break
    done
    IFS=$old_ifs
  fi
  if [ -n "$cosign_asset" ]; then
    case "$cosign_asset" in *.gz) gzip -dc "$cosign_asset" > "$COSIGN_PATH" ;; *) cp "$cosign_asset" "$COSIGN_PATH" ;; esac
    echo 'Using packaged cosign client from the signing image; no tool download.'
  else
    echo 'Packaged cosign client not found; fetching from the configured internal RHTAS CLI service.'
    curl --fail --silent --show-error --location \
      "$RHTAS_CLIENT_URL/clients/linux/cosign-amd64.gz" --output "$COSIGN_PATH.gz"
    gzip -dc "$COSIGN_PATH.gz" > "$COSIGN_PATH"
    rm -f "$COSIGN_PATH.gz"
  fi
fi
chmod +x "$COSIGN_PATH"
