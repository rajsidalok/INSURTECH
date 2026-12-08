#!/usr/bin/env bash
# Build MSK Connect custom-plugin zips and upload them to the artifacts bucket.
#
#   scripts/build-connect-plugins.sh <artifacts-bucket> [debezium-version]
#
# Each zip = one Debezium connector + the AWS MSK config providers (so connector configs can
# reference ${secretsmanager:<secret>:<key>} instead of holding passwords). Idempotent: an
# existing object is left alone, because MSK Connect plugins are immutable per revision.
set -euo pipefail

BUCKET="${1:?usage: build-connect-plugins.sh <artifacts-bucket> [debezium-version]}"
DBZ_VERSION="${2:-2.7.4.Final}"
CFG_PROVIDER_VERSION="0.4.0"
CFG_PROVIDER_URL="https://github.com/aws-samples/msk-config-providers/releases/download/r${CFG_PROVIDER_VERSION}/msk-config-providers-${CFG_PROVIDER_VERSION}-with-dependencies.zip"
MAVEN="https://repo1.maven.org/maven2/io/debezium"

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

curl -fsSL -o "$work/cfg.zip" "$CFG_PROVIDER_URL"
mkdir -p "$work/cfg" && unzip -q "$work/cfg.zip" -d "$work/cfg"

for connector in postgres mongodb; do
  key="connect-plugins/debezium-${connector}-${DBZ_VERSION}.zip"
  if aws s3api head-object --bucket "$BUCKET" --key "$key" >/dev/null 2>&1; then
    echo "exists: s3://$BUCKET/$key"
    continue
  fi
  dir="$work/$connector"
  mkdir -p "$dir"
  curl -fsSL "$MAVEN/debezium-connector-${connector}/${DBZ_VERSION}/debezium-connector-${connector}-${DBZ_VERSION}-plugin.tar.gz" \
    | tar -xz -C "$dir"
  mkdir -p "$dir/msk-config-providers"
  find "$work/cfg" -name '*.jar' -exec cp {} "$dir/msk-config-providers/" \;
  (cd "$dir" && zip -qr "$work/$connector.zip" .)
  aws s3 cp --only-show-errors "$work/$connector.zip" "s3://$BUCKET/$key"
  echo "uploaded: s3://$BUCKET/$key ($(du -h "$work/$connector.zip" | cut -f1))"
done
