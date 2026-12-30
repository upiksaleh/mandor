#!/bin/sh
# Build the wheel, install it with the example plugin in an empty environment, and use both the
# way a new user would.
set -eu
example=$PWD/docs/plugin-api/echo
folder=$(mktemp -d)
worker=
trap '[ -z "$worker" ] || kill "$worker" 2>/dev/null || :; rm -rf "$folder"' EXIT
uv build --quiet --wheel --out-dir "$folder/dist"
uv venv --quiet "$folder/venv"
uv pip install --quiet --python "$folder/venv/bin/python" "$folder"/dist/*.whl "$example"
uvx --quiet mypy@2.5.0 --strict --python-executable "$folder/venv/bin/python" "$example/src"

git init --quiet --initial-branch=main "$folder/clone"
git -C "$folder/clone" -c user.name=check -c user.email=check@example.com \
	commit --quiet --allow-empty --message first
mkdir "$folder/site"
cd "$folder/site"
PATH="$folder/venv/bin:$PATH"
mandor init
cat >mandor.yaml <<YAML
version: 1
plugins:
  enabled: [echo]
  settings: {echo: {folder: notes}}
resources:
  desired:
    - {provider: echo, kind: note, project: example, name: hello, spec: {text: Hello}}
projects:
  example:
    repositories:
      app:
        provider: github
        external_ref: owner/app
        role: public
        default_branch: main
        working_directory: $folder/clone
    agents:
      claude: {role: developer}
YAML
sed 's/^engine: .*/engine: echo/' .mandor/workflow-rules/implement.yaml >.mandor/workflow-rules/echo.yaml
mandor db migrate
mandor doctor
mandor plugin list
mandor resource apply --yes
grep -q Hello notes/hello
mandor agent register claude --client claude-code
operation=$(mandor workflow run echo --project example --input task=hello)
mandor worker run &
worker=$!
tries=0
until mandor operation status "$operation" | grep -q 'state: succeeded'; do
	tries=$((tries + 1))
	[ "$tries" -lt 20 ] || { mandor operation status "$operation"; exit 1; }
	sleep 1
done
grep -q hello "var/worktrees/$operation/ECHO.md"
echo "the example plugin finished $operation"
