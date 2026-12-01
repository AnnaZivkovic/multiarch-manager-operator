#!/usr/bin/env python3
"""Assemble shell-free runtime and SPDX inventory from a populated RPM root."""
import hashlib
import json
import os
from pathlib import Path
import posixpath
import re
import shutil
import subprocess
import sys
from urllib.parse import quote
import uuid


def dependencies(output):
    if "not found" in output:
        raise RuntimeError(output)
    # Interpreter lines have no '=>'; their names differ across architectures.
    return re.findall(r"(?:=>\s+|^\s*)(/\S+)\s+\(", output, re.MULTILINE)


def copy_path(root, out, path, seen=None):
    seen = set() if seen is None else seen
    path = posixpath.normpath(path)
    if path in seen:
        return
    seen.add(path)
    src, dst = root / path.lstrip("/"), out / path.lstrip("/")
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.is_symlink():
        target = os.readlink(src)
        if not dst.is_symlink():
            dst.symlink_to(target)
        copy_path(root, out, posixpath.join(posixpath.dirname(path), target), seen)
    elif src.is_dir():
        dst.mkdir(exist_ok=True)
        for child in sorted(src.iterdir()):
            copy_path(root, out, path + "/" + child.name, seen)
    else:
        shutil.copy2(src, dst)  # Missing required files must stop the build.


def inventory(root, out, owners):
    packages, files, relationships = {}, [], []
    for file in sorted(out.rglob("*")):
        if file.is_dir() and not file.is_symlink():
            continue
        path = "/" + str(file.relative_to(out))
        data = os.readlink(file).encode() if file.is_symlink() else file.read_bytes()
        fid = "SPDXRef-file-" + str(len(files))
        entry = {"SPDXID": fid, "fileName": "." + path,
                 "checksums": [{"algorithm": "SHA256", "checksumValue": hashlib.sha256(data).hexdigest()}],
                 "licenseConcluded": "NOASSERTION", "copyrightText": "NOASSERTION"}
        if file.is_symlink():
            entry["comment"] = "symlink:" + os.readlink(file)
        files.append(entry)
        src = root / path.lstrip("/")
        if path in ("/manager", "/enoexec-daemon", "/etc/passwd", "/etc/group", "/licenses/license.txt") or src.is_symlink():
            continue
        canonical = "/" + str(src.resolve().relative_to(root.resolve()))
        if canonical not in owners:
            raise RuntimeError("No RPM provenance for " + path)
        name, epoch, version, arch = owners[canonical]
        key = (name, epoch, version, arch)
        if key not in packages:
            pid = "SPDXRef-package-" + str(len(packages))
            evr = (epoch + ":" if epoch != "0" else "") + version
            packages[key] = {"SPDXID": pid, "name": name, "versionInfo": evr,
                             "downloadLocation": "NOASSERTION", "filesAnalyzed": False,
                             "licenseConcluded": "NOASSERTION", "licenseDeclared": "NOASSERTION",
                             "copyrightText": "NOASSERTION",
                             "comment": "RPM provenance for retained files only; complete RPM payload is not shipped.",
                             "externalRefs": [{"referenceCategory": "PACKAGE-MANAGER", "referenceType": "purl",
                                               "referenceLocator": "pkg:rpm/redhat/" + quote(name, safe="") + "@"
                                               + quote(evr, safe="") + "?arch=" + arch}]}
            relationships.append({"spdxElementId": "SPDXRef-DOCUMENT", "relationshipType": "DESCRIBES",
                                  "relatedSpdxElement": pid})
        relationships.append({"spdxElementId": packages[key]["SPDXID"], "relationshipType": "CONTAINS",
                              "relatedSpdxElement": fid})
    return {"spdxVersion": "SPDX-2.3", "dataLicense": "CC0-1.0", "SPDXID": "SPDXRef-DOCUMENT",
            "name": "mto-trimmed-runtime", "documentNamespace": "https://spdx.org/spdxdocs/mto-" + str(uuid.uuid4()),
            "creationInfo": {"created": "1970-01-01T00:00:00Z", "creators": ["Tool: mto-trim-runtime"]},
            "comment": "Runtime file inventory and retained RPM provenance; Go module SBOM is generated separately by Konflux.",
            "packages": list(packages.values()), "files": files, "relationships": relationships}


def main(root, out):
    root, out = Path(root), Path(out)
    for path in ("/manager", "/enoexec-daemon", "/usr/bin/gpg", "/usr/bin/gpg2", "/usr/bin/gpgv",
                 "/usr/bin/gpgv2", "/usr/bin/gpgconf", "/usr/bin/gpg-agent", "/usr/bin/dirmngr",
                 "/usr/lib64/libcrypto.so.3", "/usr/lib64/ossl-modules/fips.so",
                 "/etc/pki/ca-trust", "/etc/pki/tls", "/etc/ssl", "/etc/crypto-policies",
                 "/etc/gnupg", "/usr/share/gnupg", "/etc/nsswitch.conf", "/etc/os-release", "/licenses/license.txt"):
        copy_path(root, out, path)
    for pattern in ("usr/libexec/gpg-*", "usr/lib64/libnss_*.so.2", "usr/share/zoneinfo"):
        for src in sorted(root.glob(pattern)):
            copy_path(root, out, "/" + str(src.relative_to(root)))
    # Iterate to include helpers' dependencies and runtime-loaded libraries, not only Go binaries.
    checked = set()
    while True:
        pending = [p for p in out.rglob("*") if p.is_file() and not p.is_symlink() and p not in checked]
        if not pending:
            break
        for file in pending:
            checked.add(file)
            with file.open("rb") as stream:
                if stream.read(4) != b"\x7fELF":
                    continue
            path = "/" + str(file.relative_to(out))
            result = subprocess.run(["chroot", str(root), "/usr/bin/ldd", path],
                                    capture_output=True, text=True, env={**os.environ, "LC_ALL": "C"})
            if result.returncode:
                raise RuntimeError("ldd failed for " + path + ": " + result.stdout + result.stderr)
            for dep in dependencies(result.stdout):
                copy_path(root, out, dep)
    (out / "etc/passwd").write_text("nonroot:x:65532:65532:nonroot:/:/sbin/nologin\n")
    (out / "etc/group").write_text("nonroot:x:65532:\n")
    # /tmp is needed by GPG helpers; no interactive home directory is shipped.
    (out / "tmp").mkdir(mode=0o1777)
    (out / "tmp").chmod(0o1777)
    records = subprocess.check_output([
        "rpm", "--root", str(root), "-qa", "--qf",
        "[%{FILENAMES}\t%{=NAME}\t%{=EPOCHNUM}\t%{=VERSION}-%{=RELEASE}\t%{=ARCH}\\n]"], text=True)
    owners = {}
    for record in records.splitlines():
        path, *owner = record.split("\t")
        owners[path] = owner
    retained = {p["name"] for p in inventory(root, out, owners)["packages"]}
    for path, owner in owners.items():
        if owner[0] in retained and path.startswith("/usr/share/licenses/"):
            copy_path(root, out, path)
    sbom = inventory(root, out, owners)
    target = out / "usr/share/mto/runtime.spdx.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(sbom, indent=2) + "\n")


if __name__ == "__main__":
    main(*sys.argv[1:])
