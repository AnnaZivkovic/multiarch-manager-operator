#!/bin/bash
# Inspect shell-free runtime externally; requires Python 3 and tar on the host.
# Usage: ENGINE=podman hack/verify-runtime-image.sh <image>
set -euo pipefail
IMAGE=${1:?"usage: $0 <image>"}
ENGINE=${ENGINE:-podman}
root=$(mktemp -d)
container=
cleanup() {
    if [ -n "${container}" ]; then "${ENGINE}" rm "${container}" >/dev/null; fi
    rm -rf "${root}"
}
trap cleanup EXIT

[ "$("${ENGINE}" image inspect --format '{{.Config.User}}' "${IMAGE}")" = '65532:65532' ]
[ "$("${ENGINE}" image inspect --format '{{json .Config.Entrypoint}}' "${IMAGE}")" = '["/manager"]' ]
container=$("${ENGINE}" create "${IMAGE}")
"${ENGINE}" export "${container}" | tar --no-same-owner -xf - -C "${root}"
python3 - "${root}" <<'PY'
import hashlib
import json
import os
from pathlib import Path
import sys

root = Path(sys.argv[1])
sbom_path = root / 'usr/share/mto/runtime.spdx.json'
sbom = json.loads(sbom_path.read_text())
assert sbom['spdxVersion'] == 'SPDX-2.3'
assert sbom['packages'], 'empty package provenance'
for name in ('sh', 'bash', 'dash', 'busybox', 'dnf', 'microdnf', 'yum', 'rpm', 'python3'):
    for directory in ('bin', 'sbin', 'usr/bin', 'usr/sbin'):
        path = root / directory / name
        assert not path.exists() and not path.is_symlink(), f'forbidden executable: {path}'
for path in ('manager', 'enoexec-daemon', 'usr/bin/gpg2', 'usr/bin/gpg-agent', 'usr/bin/gpgconf',
             'usr/lib64/libcrypto.so.3', 'usr/lib64/ossl-modules/fips.so', 'licenses/license.txt'):
    assert (root / path).is_file(), f'missing runtime file: {path}'
assert (root / 'etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem').stat().st_size, 'empty CA bundle'
# A complete source RPM database would claim files intentionally removed by trimming.
for path in ('var/lib/rpm/rpmdb.sqlite', 'usr/lib/sysimage/rpm/rpmdb.sqlite'):
    assert not (root / path).exists(), 'untrimmed RPM database misrepresents runtime contents'
recorded = set()
for entry in sbom['files']:
    path = root / entry['fileName'].removeprefix('./')
    recorded.add(path)
    if path.is_symlink():
        assert entry['comment'] == 'symlink:' + os.readlink(path)
        data = os.readlink(path).encode()
    else:
        data = path.read_bytes()
    assert hashlib.sha256(data).hexdigest() == entry['checksums'][0]['checksumValue'], f'hash mismatch: {path}'
actual = {p for p in root.rglob('*') if (p.is_file() or p.is_symlink()) and p != sbom_path}
assert recorded == actual, f'inventory mismatch: missing={actual-recorded}, stale={recorded-actual}'
print(f"PASS: shell-free filesystem; {len(recorded)} inventoried files, {len(sbom['packages'])} RPM origins")
PY

for binary in /manager /enoexec-daemon; do
    output=$("${ENGINE}" run --rm --entrypoint "${binary}" "${IMAGE}" -h 2>&1)
    [ -n "${output}" ]
    echo "PASS: ${binary} starts"
done
"${ENGINE}" run --rm --entrypoint /usr/bin/gpg "${IMAGE}" --version >/dev/null
"${ENGINE}" run --rm --entrypoint /usr/bin/gpgconf "${IMAGE}" --show-versions >/dev/null
echo 'PASS: GPG and GPG configuration helpers start'
# Fixed public test key only; no private key is checked in.
mkdir "${root}/fixtures"
cp "$(dirname "$0")/testdata/runtime-signature/"* "${root}/fixtures/"
gpg_verify() {
    "${ENGINE}" run --rm -v "${root}/fixtures:/fixtures:ro,Z" --entrypoint /usr/bin/gpg "${IMAGE}" \
        --batch --homedir /tmp --no-default-keyring --keyring /fixtures/keyring.gpg \
        --verify /fixtures/message.sig /fixtures/message
}
gpg_verify
printf 'tampered\n' > "${root}/fixtures/message"
if gpg_verify >/dev/null 2>&1; then
    echo 'FAIL: GPG accepted tampered message' >&2
    exit 1
fi
echo 'PASS: valid signature accepted; tampered message rejected'
echo "Image size: $("${ENGINE}" image inspect --format '{{.Size}}' "${IMAGE}") bytes"
echo 'Runtime image verification passed'
