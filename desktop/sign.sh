#!/bin/sh
# Writes the signed manifest of a release:  sign.sh <version> <dir with the programs> <ed25519 private key .pem>
# Make a key once with:  openssl genpkey -algorithm ed25519 -out clad-desktop.pem
# Its public half (CLAD_DESKTOP_PUBKEY):  openssl pkey -in clad-desktop.pem -pubout -outform DER | tail -c 32 | od -An -v -tx1 | tr -d ' \n'
set -eu
version=$1 dir=$2
key=$(cd "$(dirname "$3")" && pwd)/$(basename "$3")
cd "$dir"
{
    echo "clad-desktop manifest 1"
    echo "version $version"
    for f in clad-desktop-linux-x86_64 clad-desktop-windows-x86_64.exe; do
        [ -f "$f" ] || { echo "sign.sh: $f is missing" >&2; exit 1; }
        echo "file $f $(wc -c < "$f" | tr -d ' ') $(sha256sum "$f" | cut -d' ' -f1)"
    done
} > clad-desktop.manifest
openssl pkeyutl -sign -rawin -inkey "$key" -in clad-desktop.manifest -out clad-desktop.manifest.sig
