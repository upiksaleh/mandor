#!/bin/sh
# Build the wheel, install it in an empty environment, and use it the way a new user would.
set -eu
folder=$(mktemp -d)
trap 'rm -rf "$folder"' EXIT
uv build --quiet --wheel --out-dir "$folder/dist"
uv venv --quiet "$folder/venv"
uv pip install --quiet --python "$folder/venv/bin/python" "$folder"/dist/*.whl
mkdir "$folder/site"
cd "$folder/site"
"$folder/venv/bin/mandor" init
"$folder/venv/bin/mandor" db migrate
"$folder/venv/bin/mandor" doctor
