#!/bin/sh
# Writes the signed manifest of a release:  sign.sh <version> <dir with the programs> <ed25519 private key .pem>
# Make a key once with:  openssl genpkey -algorithm ed25519 -out clad-desktop.pem
# Its public half (CLAD_DESKTOP_PUBKEY):  openssl pkey -in clad-desktop.pem -pubout -outform DER | tail -c 32 | od -An -v -tx1 | tr -d ' \n'
set -eu
version=$1 dir=$2
key=$(cd "$(dirname "$3")" && pwd)/$(basename "$3")
cd "$dir"
entry() {
    echo "file $1 $(wc -c < "$1" | tr -d ' ') $(sha256sum "$1" | cut -d' ' -f1)"
}
{
    echo "clad-desktop manifest 1"
    echo "version $version"
    for f in clad-desktop-linux-x86_64 clad-desktop-windows-x86_64.exe; do
        [ -f "$f" ] || { echo "sign.sh: $f is missing" >&2; exit 1; }
        entry "$f"
    done
    # local mode: the bundle and its optional packs, if they were built (apps without local mode pass over these lines)
    for f in "clad-local-$version-linux-x86_64.tar.zst" clad-pack-*-"$version"-linux-x86_64.tar.zst; do
        [ -f "$f" ] && entry "$f"
    done
    true
} > clad-desktop.manifest
openssl pkeyutl -sign -rawin -inkey "$key" -in clad-desktop.manifest -out clad-desktop.manifest.sig
