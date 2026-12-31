#!/bin/sh
# Build the wheel, install it with the example plugin in an empty environment, and use both the
# way a new user would.
set -eu
pages=$PWD/docs/operations
example=$PWD/docs/plugin-api/echo
tests=$PWD/tests
folder=$(mktemp -d)
worker= github=
trap 'kill $worker $github 2>/dev/null || :; rm -rf "$folder"' EXIT
uv build --quiet --wheel --out-dir "$folder/dist"
uv venv --quiet "$folder/venv"
uv pip install --quiet --python "$folder/venv/bin/python" "$folder"/dist/*.whl "$example"
uvx --quiet mypy@2.5.0 --strict --python-executable "$folder/venv/bin/python" "$example/src"

finish() {
	tries=0
	until mandor operation status "$1" | grep -q 'state: succeeded'; do
		tries=$((tries + 1))
		[ "$tries" -lt 40 ] || { mandor operation status "$1"; exit 1; }
		sleep 1
	done
}

# Print the approval an operation asks for, once it does.
approval_of() {
	tries=0
	until mandor approval list | grep "$1"; do
		tries=$((tries + 1))
		[ "$tries" -lt 40 ] || { mandor operation status "$1" >&2; exit 1; }
		sleep 1
	done | cut -d' ' -f1
}

# Print the commands of a page, and a command for each part of mandor.yaml it shows, so that the
# page always works as written. Blocks marked "console" or "yml" only show something.
steps_of() {
	awk -v clone="$folder/app" '
		/^ *```/ {
			if (is_yaml) print "YAML"
			is_yaml = /yaml$/
			is_shown = is_yaml || /sh$/
			is_first = is_yaml
			indent = index($0, "`")
			next
		}
		!is_shown || /uv tool install/ { next }
		{
			$0 = substr($0, indent)
			while (sub(/\\$/, "") && (getline more) > 0) { sub(/^ +/, "", more); $0 = $0 more }
			gsub("/home/ada/app", clone)
			gsub(/op_[a-z2-7]+/, "$operation")
			gsub(/apr_[a-z2-7]+/, "$approval")
		}
		is_first {
			# This section is there already, and the page says to replace it.
			if (/^plugins:/) print "sed -i.old \"/^plugins:/,/^\\$/d\" mandor.yaml"
			print "cat >>mandor.yaml <<YAML"
			is_first = 0
		}
		/^mandor worker run/ { $0 = $0 " & worker=$!" }
		/^mandor workflow run/ { $0 = "operation=$(" $0 ")" }
		/^mandor approval list/ { $0 = "approval=$(approval_of \"$operation\")" }
		/^mandor approval approve/ { $0 = $0 " --yes" }
		/^mandor operation status/ { sub("mandor operation status", "finish") }
		{ print }
	' "$pages/$1" >"$folder/steps"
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

steps_of quick-start.md
. "$folder/steps"
git -C "$folder/origin" show "mandor/$operation:hello.txt" | grep -q hello
echo "the quick start published $operation"
kill "$worker"
wait "$worker"

# What the guide for pull requests asks for on top of that: an App, an issue 12, and a second agent.
mkdir -p "$folder/github/owner" "$HOME/.config/mandor"
ln -s "$folder/origin" "$folder/github/owner/app.git"
"$folder/venv/bin/python" "$tests/fake_github.py" "$folder/github" &
github=$!
until [ -x "$folder/github/bin/mandor" ]; do sleep 0.1; done
cp "$folder/github/github-app.pem" "$HOME/.config/mandor/"
cat >"$folder/venv/bin/claude" <<'AGENT'
#!/bin/sh
for session; do :; done
case $(cat) in
*"write a short plan"*) answer='Branch: feat/12-say-goodbye\nCommit: feat: say goodbye' ;;
*) echo goodbye >goodbye.txt; answer=Done ;;
esac
printf '{"is_error":false,"result":"%s","session_id":"%s"}\n' "$answer" "$session"
AGENT
cat >"$folder/venv/bin/codex" <<'AGENT'
#!/bin/sh
cat >/dev/null
cat <<'END'
{"type":"thread.started","thread_id":"1"}
{"type":"item.completed","item":{"type":"agent_message","text":"{\"verdict\":\"approve\",\"summary\":\"Fine.\",\"findings\":[]}"}}
END
AGENT
chmod +x "$folder/venv/bin/codex"
PATH="$folder/github/bin:$PATH"
mandor worker run &
worker=$!
steps_of issue-to-pull-request.md
. "$folder/steps"
mandor operation status "$operation" | grep 'pull request: https://github.com/owner/app/pull/13'
git -C "$folder/origin" show feat/12-say-goodbye:goodbye.txt | grep -q goodbye
echo "the guide for pull requests opened one for $operation"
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
