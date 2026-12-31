#!/usr/bin/env bash
# Complete Cognis instances that federate, for the qualification in docs/specs/08-federation.md
# (section 15). Needs Docker with Compose and buildx, OpenSSL, about 6 GB of memory, and nothing
# that costs money. Nothing in it can reach a real host.
#
#   stack.sh up         build, start and set up a, k and c
#   stack.sh up old     the same for n, which has no federation key, from the commit OLD
#   stack.sh update     migrate n and replace its second controller, and then the first one
#   stack.sh down       stop and remove everything: containers, data, keys and passwords
#   stack.sh test ...   run the browser tests of a, k and c (arguments go to Playwright)
#   stack.sh no-key     start n from OLD, use it, update it step by step, and compare
#   stack.sh all        up, test and no-key, one after the other. Leaves the stack for a look
#   stack.sh compose .. any docker compose command for this stack, such as "logs a1"
#
# OLD is the commit from which n is updated: by default the main that this branch contains.
set -euo pipefail
umask 077
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../../.." && pwd)
export FED_STATE=${FED_STATE:-$root/.local/federation-stack}

compose() {
  [ -f "$FED_STATE/env" ] || { echo "The stack is not up." >&2; exit 1; }
  docker compose --env-file "$FED_STATE/env" -f "$here/compose.yml" --profile update "$@"
}

secret() { openssl rand -hex 16; }

# What an operator prepares once, as docs/guide/deployment.md says.
prepare() {
  [ -f "$FED_STATE/env" ] && return
  mkdir -p "$FED_STATE"/{tls,public,shared,a,n}
  local dir
  (
    cd "$FED_STATE/tls"
    openssl ecparam -genkey -name prime256v1 -noout -out ca.key
    openssl req -x509 -new -key ca.key -days 30 -subj "/CN=Synthetic test authority" \
      -addext "basicConstraints=critical,CA:TRUE" -addext "keyUsage=critical,keyCertSign" -out ca.pem 2>/dev/null
    openssl ecparam -genkey -name prime256v1 -noout -out server.key
    openssl req -new -key server.key -subj "/CN=example.test" -out server.csr 2>/dev/null
    printf 'subjectAltName=%s\nextendedKeyUsage=serverAuth\n' \
      "DNS:a.example.test,DNS:k.example.test,DNS:c.example.test,DNS:n.example.test,DNS:family.example.test,DNS:agent.example.test,DNS:program.example.test" > server.ext
    openssl x509 -req -in server.csr -CA ca.pem -CAkey ca.key -CAcreateserial -days 30 \
      -extfile server.ext -out server.pem 2>/dev/null
  )
  # Instances in HA mode get their keys from the operator. n gets none for federation.
  for dir in a n; do
    openssl ecparam -genkey -name prime256v1 -noout | openssl pkcs8 -topk8 -nocrypt -out "$FED_STATE/$dir/private.pem"
    openssl ec -in "$FED_STATE/$dir/private.pem" -pubout -out "$FED_STATE/$dir/public.pem" 2>/dev/null
    openssl rand 32 | base64 | tr '+/' '-_' | tr -d '\n' > "$FED_STATE/$dir/secrets.key"
  done
  docker run --rm cognis-federation:new python -c \
    'from cognis.core.federation.keys import FederationKeySet; print(FederationKeySet.generate().to_json().decode())' \
    > "$FED_STATE/a/federation.json"
  for dir in a n public; do cp "$FED_STATE/tls/ca.pem" "$FED_STATE/$dir/"; done
  # The containers read these files as other users.
  chmod 711 "$FED_STATE"
  chmod -R a+rX "$FED_STATE"/{tls,public,shared,a,n}
  cat > "$FED_STATE/env" <<EOF
FED_STATE=$FED_STATE
FED_PASSWORD=synthetic-$(secret)
FED_DB_PASSWORD=$(secret)
FED_S3_USER=stack$(openssl rand -hex 4)
FED_S3_PASSWORD=$(secret)
FED_SIGNING_SECRET=$(secret)$(secret)
FED_OUTSIDE_TOKEN=synthetic-$(secret)
EOF
}

up() {
  docker build -q -t cognis-federation:new "$root"
  docker build -q --target minimal -f "$root/Dockerfile.executor" -t cognis-federation-executor:new "$root"
  prepare
  compose up -d --wait helpers nginx postgres redis qdrant minio
  if [ "${1:-}" = old ]; then
    rm -rf "$FED_STATE/old" && mkdir "$FED_STATE/old"
    git -C "$root" archive "${OLD:-$(git -C "$root" merge-base origin/main HEAD)}" | tar -x -C "$FED_STATE/old"
    docker build -q -t cognis-federation:old "$FED_STATE/old"
    compose run --rm n-upgrade
    compose up -d --wait --no-deps n1 n2 n-intaris n-mnemory
    compose up -d --no-deps n-executor
    compose exec -T helpers python seed.py n
  else
    docker build -q -t cognis-federation-outside:new "$here/outside"
    compose up -d outside-agent outside-program
    compose up -d --wait a1 a2 k1 c1 {a,k,c}-{intaris,mnemory}
    compose up -d {a,k,c}-executor a-isolated
    compose exec -T helpers python seed.py a k c
    # An Intaris that started before its controller had keys refuses it for up to 30 seconds.
    sleep 30
  fi
}

# A rolling update as the guide for high availability describes it: first the schema, then one
# controller after the other. Each call takes one step.
update() {
  local controller=n2
  if grep -q FED_N2_IMAGE "$FED_STATE/env"; then controller=n1; else
    echo FED_N_IMAGE=cognis-federation:new >> "$FED_STATE/env"
    compose run --rm n-upgrade
  fi
  echo "FED_$(echo "$controller" | tr n N)_IMAGE=cognis-federation:new" >> "$FED_STATE/env"
  compose rm -fs "$controller-watch"
  compose up -d --wait --no-deps "$controller"
  compose up -d --no-deps "$controller-watch"
}

playwright() { (cd "$root/ui" && npx playwright test -c playwright.federation-stack.config.ts "$@"); }

no_key() {
  up old
  playwright --project=no-key -g "before the update"
  update
  playwright --project=no-key -g "in the middle of the update"
  update
  playwright --project=no-key -g "after the update"
}

all() {
  local failed=0
  up
  "$0" test || failed=1
  compose stop  # Room for n.
  "$0" no-key || failed=1
  return $failed
}

down() {
  [ -f "$FED_STATE/env" ] && compose down -v --remove-orphans
  docker image rm -f cognis-federation{:new,:old,-executor:new,-outside:new} >/dev/null 2>&1 || true
  rm -rf "$FED_STATE"
}

command=${1:-}
shift || true
case $command in
  up) up "$@" ;;
  update) update ;;
  down) down ;;
  test) if [[ " $* " == *" --project"* ]]; then playwright "$@"; else playwright --project=chromium --project=webkit "$@"; fi ;;
  no-key) no_key ;;
  all) all ;;
  compose) compose "$@" ;;
  *) sed -n 2,18p "$0"; exit 2 ;;
esac
