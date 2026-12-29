#!/bin/sh
# Run the tests that need a second system user, in a container. Needs Docker.
# Usage: scripts/check-run-as.sh [image [pytest arguments]]
set -eu
image=${1:-ubuntu:26.04}
[ $# -eq 0 ] || shift
tag=mandor-system-tests:$(printf %s "$image" | tr -c 'a-z0-9' '-')
docker build --quiet --tag "$tag" --build-arg "IMAGE=$image" tests/system
# Copied, not mounted: the container is another machine, with another environment and other users.
git ls-files --cached --others --exclude-standard -z |
	COPYFILE_DISABLE=1 tar --no-xattrs --null -T - -cf - |
	docker run --rm --init --interactive "$tag" sh -c \
		'tar -xf - && uv sync --quiet && exec uv run --no-sync pytest tests/system "$@"' sh "$@"
