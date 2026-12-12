#!/bin/sh
# Regenerates the self-hosted site assets: icon module (UI + brand logos) and Geist fonts.
set -e
cd "$(dirname "$0")"
[ -d node_modules/@material-symbols/svg-400 ] || npm ci --no-audit --no-fund --silent
node build.mjs
