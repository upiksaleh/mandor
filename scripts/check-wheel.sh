#!/bin/sh
# Build the wheel, install it with the example plugin in an empty environment, and use both the
# way a new user would.
set -eu
page=$PWD/docs/operations/quick-start.md
example=$PWD/docs/plugin-api/echo
folder=$(mktemp -d)
worker=
trap '[ -z "$worker" ] || kill "$worker" 2>/dev/null || :; rm -rf "$folder"' EXIT
uv build --quiet --wheel --out-dir "$folder/dist"
uv venv --quiet "$folder/venv"
uv pip install --quiet --python "$folder/venv/bin/python" "$folder"/dist/*.whl "$example"
uvx --quiet mypy@2.5.0 --strict --python-executable "$folder/venv/bin/python" "$example/src"

finish() {
	tries=0
	until mandor operation status "$1" | grep -q 'state: succeeded'; do
		tries=$((tries + 1))
		[ "$tries" -lt 20 ] || { mandor operation status "$1"; exit 1; }
		sleep 1
	done
}

# What the quick start asks for: a clone with an origin, a name, and an agent.
HOME=$folder PATH="$folder/venv/bin:$PATH"
export HOME PATH
git config --global user.name check
git config --global user.email check@example.com
git init --quiet --bare --initial-branch=main "$folder/origin"
git init --quiet --initial-branch=main "$folder/app"
git -C "$folder/app" commit --quiet --allow-empty --message first
git -C "$folder/app" remote add origin "$folder/origin"
git -C "$folder/app" push --quiet origin main
printf '#!/bin/sh\necho hello >hello.txt\n' >"$folder/venv/bin/claude"
chmod +x "$folder/venv/bin/claude"

# The commands and the YAML of the page itself, so that it always works as written.
awk -v clone="$folder/app" '
	/^ *```/ {
		if (is_yaml) print "YAML"
		is_yaml = /yaml$/
		is_shown = is_yaml || /sh$/
		if (is_yaml) print "cat >>mandor.yaml <<YAML"
		next
	}
	!is_shown || /uv tool install/ { next }
	{
		sub(/^   /, "")
		gsub("/home/ada/app", clone)
		gsub("op_apzycrhcmlff", "$operation")
	}
	/^mandor worker run/ { $0 = $0 " & worker=$!" }
	/^mandor workflow run/ { $0 = "operation=$(" $0 ")" }
	/^mandor operation status/ { sub("mandor operation status", "finish") }
	{ print }
' "$page" >"$folder/steps"
. "$folder/steps"
git -C "$folder/origin" show "mandor/$operation:hello.txt" | grep -q hello
echo "the quick start published $operation"
kill "$worker"
wait "$worker"

mkdir "$folder/site"
cd "$folder/site"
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
        working_directory: $folder/app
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
finish "$operation"
grep -q hello "var/worktrees/$operation/ECHO.md"
echo "the example plugin finished $operation"
