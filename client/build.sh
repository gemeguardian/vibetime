#!/bin/sh
# Cross-compile the vibetime client into ../dist (served by the server at /download/<os>/<arch>).
#   VERSION=0.2.1 ./build.sh
set -eu
cd "$(dirname "$0")"
VERSION="${VERSION:-$(sed -n 's/^__version__ = "\(.*\)"/\1/p' ../vibetime/__init__.py)}"
OUT="${OUT:-../dist}"
GO="${GO:-$(command -v go || echo /usr/local/go/bin/go)}"
mkdir -p "$OUT"
for target in linux/amd64 linux/arm64 darwin/amd64 darwin/arm64 windows/amd64 windows/arm64; do
  os=${target%/*}
  arch=${target#*/}
  ext=""
  [ "$os" = windows ] && ext=.exe
  CGO_ENABLED=0 GOOS=$os GOARCH=$arch "$GO" build -trimpath -ldflags "-s -w -X main.Version=$VERSION" \
    -o "$OUT/vibetime-$os-$arch$ext.tmp" .
  mv -f "$OUT/vibetime-$os-$arch$ext.tmp" "$OUT/vibetime-$os-$arch$ext"
  echo "built $OUT/vibetime-$os-$arch$ext"
done
echo "$VERSION" > "$OUT/version.txt"
(cd "$OUT" && sha256sum vibetime-* > SHA256SUMS)
echo "version $VERSION"
