#!/usr/bin/env bash
# Everything in containers of their own: names, volumes and network begin with the project name, nothing else on this machine is touched, no port is open to the outside.
#   docker/dtao.sh start      the past (hours to days), the first scores, then the service and the page on http://127.0.0.1:8080. Stopped or failed: type it again, it goes on
#   docker/dtao.sh start --short   a short test of all of this: only the subnets of the last 14 days (DTAO_SHORT_DAYS). About an hour with a paid archive node or your own, about 5 hours with the free public nodes. Everything it shows says so
#   docker/dtao.sh plan       what that needs: requests, hours, disk. Starts only the database
#   docker/dtao.sh report     a score at the block of https://dtao.today and the list of differences, in report.txt; the service pauses meanwhile
#   docker/dtao.sh status     what runs, the newest lines of the log
#   docker/dtao.sh check      is everything there that the service needs
#   docker/dtao.sh facts      the lists of miners again from the chain, then a restart of the service. Not needed: the service continues them once a day
#   docker/dtao.sh recompute 51   one subnet again, chain values read afresh; the service pauses meanwhile
#   docker/dtao.sh service WORDS  a command of the service, for example: hold scores "why", release scores
#   docker/dtao.sh restart    restarts the service
#   docker/dtao.sh stop       stops, keeps the data
#   docker/dtao.sh remove [yes]   stops and deletes the containers, the volumes with all data, and the image it built
# Settings: the file .env (see .env.example) and config/config.toml, which is made from it once.
set -euo pipefail
cd -P "$(dirname "${BASH_SOURCE[0]}")/.."
die() { echo "STOP: $*" >&2; exit 2; }
[ -z "${2:-}" ] || [[ "$1" =~ ^(recompute|service|remove)$ ]] || [[ "$*" =~ ^(start|plan)\ --short$ ]] || { echo "STOP: $1 takes no \"${*:2}\"" >&2; exit 2; }
case "${1:-}" in
  plan|start) [ -f .env ] || cp .env.example .env ;;
  report|status|check|facts|service|restart|stop|remove) ;;
  recompute) [[ "${2:-}" =~ ^[0-9]+$ ]] || die "which subnet? For example: docker/dtao.sh recompute 51" ;;
  *) sed -n '2,/^set /{/^#/p}' docker/dtao.sh; exit 1 ;;
esac
docker compose version > /dev/null 2>&1 || die "Docker with its compose plugin is needed ($(command -v docker > /dev/null && echo "docker is here, the plugin is not" || echo "there is no docker here")): https://docs.docker.com/engine/install/ . Without Docker: INSTALL.md, Without containers"
if [ -f .env ]; then set -a; . ./.env; set +a; fi
P="${DTAO_PROJECT:-dtao-live}" DIR="${DTAO_DATA_DIR:-}" MARK=.dtao-live-data
[[ "$P" =~ ^[a-z0-9][a-z0-9_-]*$ ]] || die "DTAO_PROJECT may have small letters, digits, - and _ only"
[[ -z "$DIR" || "$DIR" =~ ^/[^:\ ]*[^:\ /]$ ]] || die "DTAO_DATA_DIR must be a whole path like /big/dtao-live, without spaces and without a / at the end"
export COMPOSE_PROJECT_NAME="$P"
export DTAO_GID="$(id -g)"                                              # the service may read config/ through this group, nobody else may

# ---- is this installation ours? Two folders must never share a project name, and data of somebody else is never adopted or deleted
OURS=.installation                                                      # "project number", made by the first start; the same line is the mark in DTAO_DATA_DIR
HAVE="" AT="" NEW=""
volume() {                                                              # HAVE = the volume of the database exists, AT = its folder; empty = where Docker keeps its volumes
  local all; all=$'\n'"$(docker volume ls -q)"$'\n' || die "Docker does not answer"
  [[ "$all" == *$'\n'"${P}_db"$'\n'* ]] || return 0
  AT="$(docker volume inspect -f '{{if .Options}}{{.Options.device}}{{end}}' "${P}_db")" || die "Docker does not answer"
  HAVE=1
}
marked() { [ -s "$OURS" ] && cmp -s "$OURS" "$1/$MARK"; }
ours() {
  local at was other
  at="$(docker ps -a --filter "label=com.docker.compose.project=$P" --format '{{.Label "com.docker.compose.project.working_dir"}}' | sort -u)"
  [ -z "$at" ] || [ "$at" = "$PWD" ] || die "Docker has a project $P already, of the folder $at. Choose another DTAO_PROJECT in .env. (Did you move this folder? Then: docker compose -p $P down, and again.)"
  other="$(docker volume ls -q --filter "label=com.docker.compose.project=$P")"
  if [ -s "$OURS" ]; then
    was="$(cut -d' ' -f1 "$OURS")"
    [ "$was" = "$P" ] || die "this folder is the project $was. Put DTAO_PROJECT=$was back into .env; to change the name, remove first"
  elif [ -n "$at$other" ]; then
    die "Docker has a project $P that this folder did not make. Choose another DTAO_PROJECT in .env"
  fi
}
same_place() {                                                          # the data stays where the first start put it
  [ -z "$HAVE" ] || [ "$AT" = "${DIR:+$DIR/db}" ] || die "the data of this installation is in ${AT:-the volumes of Docker}. Put DTAO_DATA_DIR back; to change it, remove first"
}
mounted() {                                                             # the database was made here, but the folder has no mark
  [ -z "$HAVE" ] || die "the data of this installation should be in $DIR, and is not. Is the disk mounted? (Lost for good: docker compose -p $P down --volumes, delete $PWD/$OURS, and start again)"
}
take_folder() {
  [ -n "$DIR" ] || return 0
  if [ -e "$DIR/$MARK" ]; then marked "$DIR" || die "$DIR has the data of another installation"
  else
    mounted
    [ -z "$(ls -A "$DIR" 2>/dev/null)" ] || die "$DIR is not empty and not ours. DTAO_DATA_DIR must be a new or an empty folder"
    mkdir -p "$DIR"; cp "$OURS" "$DIR/$MARK"
  fi
  mkdir -p "$DIR/db" "$DIR/data"
}
ours
case "$1" in start|report|facts|recompute|remove)                       # one of these at a time, also in two windows
  exec 9> .lock; flock -n 9 || die "another command of this folder is still working (start, report, recompute, facts). Wait for it, or end it with Ctrl-C there" ;;
esac

C=(docker compose -f compose.yaml)
[ -z "${DTAO_DISK_DEVICE:-}" ] || C+=(-f docker/compose.disk.yaml)
[ "${DTAO_HOST_NETWORK:-0}" != 1 ] || C+=(-f docker/compose.host.yaml)
[ -z "$DIR" ] || C+=(-f docker/compose.data.yaml)
app() { "${C[@]}" run --rm --no-deps -T app python -u -m "$@" < /dev/null; }
make_config() { "${C[@]}" run --rm --no-deps -T app python /app/docker/make_config.py < .env; }
sweep() { docker run --rm --user 0 --network none --entrypoint rm -v "$1:/x" "$(sed -n 's/^ *image: *\(postgres[^ ]*\).*/\1/p' compose.yaml)" -rf "${@:2}"; }     # the files belong to users of the containers, so a container deletes them
database() {                                                            # never deletes anything: only the command "remove" does
  [ -z "$NEW" ] || echo "Making the database. If that fails, it shows after 10 minutes at the latest; its lines at once: docker compose -p $P logs db"
  "${C[@]}" up -d --wait db && return 0
  "${C[@]}" logs --tail 15 db || true
  die "the database does not start: its last lines are above. If it never ran before, it may be half made: when the cause is gone, type docker/dtao.sh remove, then start"
}
ready() {
  local kind; kind="$(docker info -f '{{.SecurityOptions}}')" || die "Docker does not answer"
  case "$kind" in *name=rootless*|*name=userns*) die "rootless Docker and user namespaces are not supported (INSTALL.md)" ;; esac
  { chmod a+r docker/pg_hba.conf docker/init-db.sh src/dtao_live/deploy/roles.sql && chmod a+x docker/init-db.sh; } || die "the files of this folder belong to another user"
  "${C[@]}" config --quiet                                              # a mistake in .env or an old Docker shows here, before anything is made
  volume; same_place
  [ -s "$OURS" ] || { NEW=1; echo "$P $(date +%s)-$RANDOM$RANDOM" > "$OURS"; }
  take_folder
  mkdir -p config/secrets
  "${C[@]}" build --quiet app
  [ -s config/config.toml ] || { (umask 077; make_config > config/config.toml.new); mv config/config.toml.new config/config.toml; }
  { chgrp -R "$DTAO_GID" config && find config -type d -exec chmod 750 {} + && find config -type f -exec chmod 640 {} +; } || die "config/ has files of another user: use the same user for every command"
  database
}
again() {
  local left; left="$(docker ps -q --filter "label=com.docker.compose.project=$P" --filter "label=com.docker.compose.oneoff=True")" || true
  [ -z "$left" ] || docker stop -t 30 $left > /dev/null || true         # a step that did not end with us: two may not write at once
  [ -z "$RAN" ] || "${C[@]}" up -d || echo "The service could not be started again: docker/dtao.sh restart"
}
pause() {                                                               # one writer at a time. Whatever happens after this, the service runs again if it ran before; stopped before = stopped after
  RAN="$("${C[@]}" ps -q app)"
  trap 'code=$?; trap "" INT TERM; trap - EXIT; again; exit $code' EXIT
  trap 'exit 130' INT; trap 'exit 143' TERM
  [ -z "$RAN" ] || "${C[@]}" stop app
}
insist() {                                                              # 1 = an answer did not come: again after a pause. Everything else needs a person
  local code
  until "$@"; do
    code=$?; [ "$code" = 1 ] || exit "$code"
    echo "again in 5 minutes (Ctrl-C stops; the same command goes on from here)"; sleep 300
  done
}

case "$1" in
  plan)   ready; SHORT=(); [ "${2:-}" != --short ] || SHORT=(--short "${DTAO_SHORT_DAYS:-14}"); app dtao_live.bootstrap plan ${SHORT[@]+"${SHORT[@]}"} --config /config/config.toml ;;
  start)
    ready; pause
    SHORT=(); [ "${2:-}" != --short ] || SHORT=(--short "${DTAO_SHORT_DAYS:-14}")
    insist app dtao_live.bootstrap run ${SHORT[@]+"${SHORT[@]}"} --config /config/config.toml --node-after "${DTAO_NODE_AFTER_MINUTES:-30}" --threads "${DTAO_SQD_STREAMS:-3}"
    app dtao_live.db.migrate "host=/var/run/postgresql port=5432 dbname=dtao user=dtao_migrate"          # the tables of a newer version
    insist app dtao_live.service once --deep --config /config/config.toml                                # the missing blocks and the first scores
    trap - EXIT
    "${C[@]}" up -d
    echo "RUNNING. The page: http://127.0.0.1:${DTAO_PORT:-8080}   Compare with the site: docker/dtao.sh report" ;;
  report)
    ready; pause
    app dtao_live.report --config /config/config.toml ${DTAO_SITE_LIVE:+--live "$DTAO_SITE_LIVE"} ${DTAO_SITE_LINKS:+--site "$DTAO_SITE_LINKS"} | tee report.txt
    echo "The text above is in report.txt" ;;
  status) "${C[@]}" ps; "${C[@]}" logs --tail 20 app ;;
  check)  ready; app dtao_live.service check --config /config/config.toml ;;
  facts)  ready; pause; app dtao_live.bootstrap facts --config /config/config.toml ;;
  recompute) ready; pause; app dtao_live.recompute "$2" --config /config/config.toml ;;
  service) shift; ready; app dtao_live.service "$@" --config /config/config.toml ;;
  restart) "${C[@]}" restart app ;;
  stop)   "${C[@]}" stop ;;
  remove)
    volume
    at="$DIR"; [ -z "$HAVE" ] || at="${AT%/db}"                          # where the data really is, whatever .env says by now
    if [ -n "$at" ] && ! marked "$at"; then DIR="$at"; mounted; fi
    echo "This deletes the containers, volumes and image of the project $P, with the whole database${at:+ in $at}. config/ and report.txt stay."
    a="${2:-}"; [ "$a" = yes ] || read -r -p "Type yes: " a; [ "$a" = yes ] || exit 1
    "${C[@]}" down --volumes --remove-orphans
    if [ -n "$at" ] && [ -d "$at" ]; then
      if marked "$at"; then sweep "$at" /x/db /x/data "/x/$MARK"
      else echo "LEFT: $at has no mark of this installation, so nothing in it was deleted"; fi
    fi
    docker image rm "$P-app" || true
    rm -f "$OURS" ;;
esac
