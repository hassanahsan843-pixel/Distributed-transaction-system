#!/usr/bin/env bash
# The whole system in a Kubernetes cluster on this computer (kind). Needs kind, helm and kubectl, and about 10 GB of memory.
#   scripts/cluster.sh up [staging | production-like]    creates the cluster and everything in it. Safe to repeat
#   scripts/cluster.sh deploy [TAG]                      a release of the images dtps-*:TAG. Goes back by itself if it is bad
#   scripts/cluster.sh smoke                             is the system usable from outside?
#   scripts/cluster.sh watch [SECONDS] [REVISION]        asks again and again. If too much fails, it goes back to REVISION
#   scripts/cluster.sh tester                            starts the pod from which tests enter, only in staging
#   scripts/cluster.sh kubectl ...                       kubectl for this cluster. Your own settings are never changed
#   scripts/cluster.sh down                              deletes the cluster and all its data
# LOADED=1 says that the images of a release are in the cluster already. VALUES="file ..." adds values, REGISTRY=host/path/ takes the images from there, by the digests in the file DIGESTS.
# Pages: https://localhost:8443, https://admin.localhost:8443, https://operations.localhost:8443
set -euo pipefail
cd "$(dirname "$0")/.."
export MSYS_NO_PATHCONV=1
name=${CLUSTER:-dtps}
folder=.cluster; mkdir -p "$folder"
export KUBECONFIG="$PWD/$folder/$name.kubeconfig"
[ -z "$(command -v cygpath)" ] || KUBECONFIG=$(cygpath -m "$KUBECONFIG")
here=infrastructure/kubernetes
services=(identity account ledger transaction notification reporting risk reconciliation)
say() { echo "[$(date -u +%T)] $*"; }
image() { sed -n "s/^$1=//p" infrastructure/docker/images.env; }
environment() { cat "$folder/$name.environment" 2>/dev/null || echo staging; }

# The versions of all other images, in the form that the charts read
{ echo "images:"; sed -n 's/^\([A-Z0-9_]*\)=\(.*\)$/  \1: "\2"/p' infrastructure/docker/images.env; } > "$folder/images.$$"
mv -f "$folder/images.$$" "$folder/images.yaml" # in one step, because another call may read it at this moment

chart() { # release, namespace, further arguments
  local release=$1 space=$2; shift 2
  helm upgrade --install "$release" "$here/charts/$release" -n "$space" -f "$folder/images.yaml" --wait --timeout "${PATIENCE:-10m}" "$@" >/dev/null
}
application() { # tag, further arguments
  local extra=() file
  for file in ${VALUES:-}; do extra+=(-f "$file"); done
  [ -z "${DIGESTS:-}" ] || extra+=(-f "$DIGESTS")
  chart dtps dtps-app --history-max 40 "${@:2}" -f "$here/environments/$(environment).yaml" "${extra[@]}" --set-file gatewayConfig=infrastructure/envoy/envoy.yaml \
    --set "image.tag=$1,image.registry=${REGISTRY:-}"
}
load() { kind load docker-image --name "$name" "$@" 2>&1 | grep -v "already present\|not yet present" || true; }
own() { printf "dtps-%s:$1\n" "${services[@]}" web; }

# Not all at once: 50 processes that start together take the processors from the requests. Who is called comes before the caller
stages=("identity account" "ledger risk" transaction "notification reporting" "reconciliation web")
in_stages() { # tag
  local -A old; local service stage space migrate=true
  for service in "${services[@]}" web; do space=dtps-app; [ "$service" != web ] || space=dtps-edge; old[$service]=$(kubectl -n $space get deployment "$service" -o jsonpath='{.spec.template.spec.containers[0].image}') || return 1; done
  for stage in "${stages[@]}"; do
    for service in $stage; do unset "old[$service]"; done
    local keep=(); for service in "${!old[@]}"; do keep+=(--set-string "keep.$service=${old[$service]}"); done
    application "$1" --set "migrate=$migrate" "${keep[@]}" || return 1
    migrate=false; say "new: $stage"
  done
}
back_to() { # revision. The stages in the opposite order, and only those that were begun
  local step; step=$(helm -n dtps-app history dtps --max 1 | awk 'END { print $1 }')
  while [ "$step" -gt "$1" ]; do
    step=$((step - 1)); helm -n dtps-app rollback dtps "$step" --history-max 40 --wait --timeout 5m >/dev/null; say "as in revision $step"
  done
}

smoke() {
  local site=https://localhost:8443 password token code
  ask() { curl -sk --max-time 15 --retry 5 --retry-all-errors --retry-delay 2 "$@"; }
  ask "$site/" | grep 'id="root"' >/dev/null || { echo "the page of customers does not load"; return 1; }
  ask "$site/api/v1/health" | grep ok >/dev/null || { echo "the gateway does not answer"; return 1; }
  password=$(kubectl -n dtps-app get secret dtps-identity-setup -o jsonpath='{.data.dtps_admin_password}' | base64 -d)
  # The password goes through standard input, so it is not in the list of processes
  token=$(printf '{"email":"admin@dtps.local","password":"%s"}' "$password" | ask -H 'Content-Type: application/json' --data-binary @- "$site/api/v1/auth/login" |
    sed -n 's/.*"access_token": *"\([^"]*\)".*/\1/p')
  [ -n "$token" ] || { echo "nobody can sign in"; return 1; }
  # One question for each service, through the gateway and into the service
  for path in users/me accounts transactions ledger/trial-balance notifications audit risk/reviews admin/reconciliation/runs; do
    code=$(printf 'header = "Authorization: Bearer %s"' "$token" | ask -K - -o /dev/null -w '%{http_code}' "$site/api/v1/$path")
    case $code in 2* | 403 | 404 | 422) ;; *) echo "/api/v1/$path answers $code"; return 1 ;; esac
  done
}

case ${1:-} in
  up)
    echo "${2:-staging}" > "$folder/$name.environment"
    kind get clusters 2>/dev/null | grep -x "$name" >/dev/null || kind create cluster --name "$name" --config "$here/kind.yaml" --kubeconfig "$KUBECONFIG" --wait 3m
    kind get kubeconfig --name "$name" > "$KUBECONFIG"; chmod 600 "$KUBECONFIG"
    kubectl apply -f "$here/namespaces.yaml" >/dev/null
    if [ -n "${REGISTRY_LOGIN:-}" ]; then # user:password, read from the environment only
      for space in dtps-app dtps-edge; do
        printf '{"auths":{"%s":{"auth":"%s"}}}' "${REGISTRY%%/*}" "$(printf %s "$REGISTRY_LOGIN" | base64 -w0)" |
          kubectl -n $space create secret generic registry --type=kubernetes.io/dockerconfigjson --from-file=.dockerconfigjson=/dev/stdin --dry-run=client -o yaml | kubectl apply -f - >/dev/null
        until kubectl -n $space patch serviceaccount default -p '{"imagePullSecrets":[{"name":"registry"}]}' >/dev/null 2>&1; do sleep 1; done
      done
    fi
    if ! kubectl -n dtps-app get secret dtps-identity >/dev/null 2>&1; then
      # Random, and only in the memory of this command and in the cluster
      docker run --rm -u 0 --network none --tmpfs /secrets --entrypoint python "${IDENTITY_IMAGE:-dtps-identity:${TAG:-local}}" -m dtps_kit.local_secrets kubernetes /secrets | kubectl create -f - >/dev/null
      say "made the secrets"
    fi
    if ! kubectl -n dtps-edge get secret dtps-tls >/dev/null 2>&1; then
      openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 365 -subj "/CN=localhost" \
        -addext "subjectAltName=DNS:localhost,DNS:admin.localhost,DNS:operations.localhost" -keyout .cluster/tls.key -out .cluster/tls.crt 2>/dev/null
      kubectl -n dtps-edge create secret tls dtps-tls --cert=.cluster/tls.crt --key=.cluster/tls.key >/dev/null
    fi
    if [ -z "${REGISTRY:-}" ]; then own "${TAG:-local}" | xargs kind load docker-image --name "$name" >/dev/null 2>&1; fi
    load dtps-backup:local
    say "loaded the images"
    helm upgrade --install traefik traefik --repo https://traefik.github.io/charts --version 43.4.0 -n dtps-ingress -f "$here/traefik.yaml" \
      --set "image.tag=$(image INGRESS_IMAGE | sed 's/^traefik://')" --wait --timeout 5m >/dev/null
    kubectl apply -f https://github.com/kubernetes-sigs/metrics-server/releases/download/v0.9.2/components.yaml >/dev/null
    kubectl -n kube-system get deployment metrics-server -o yaml | grep kubelet-insecure-tls >/dev/null ||
      kubectl -n kube-system patch deployment metrics-server --type=json -p '[{"op":"add","path":"/spec/template/spec/containers/0/args/-","value":"--kubelet-insecure-tls"}]' >/dev/null
    say "ingress and processor measurements"
    kubectl -n dtps-obs create configmap dashboards --from-file=infrastructure/monitoring/dashboards --dry-run=client -o yaml | kubectl apply --server-side -f - >/dev/null
    files=()
    for f in alerts:alerts collector:collector tempo:tempo loki:loki alertmanager:alertmanager datasources:grafana-datasources provider:grafana-dashboards; do
      files+=(--set-file "files.${f%%:*}=infrastructure/monitoring/${f##*:}.yaml")
    done
    chart dtps-data dtps-data --set-file postgresHba=infrastructure/postgres/pg_hba.conf & data=$!
    chart dtps-observability dtps-obs --set "tests=$([ "$(environment)" = staging ] && echo true || echo false)" "${files[@]}" & observability=$!
    wait $data; wait $observability
    say "databases, events and monitoring"
    application "${TAG:-local}"
    say "the application"
    smoke; say "usable: https://localhost:8443"
    ;;
  deploy)
    [ -n "${REGISTRY:-}${LOADED:-}" ] || own "${2:-local}" | xargs kind load docker-image --name "$name" >/dev/null 2>&1
    before=$(helm -n dtps-app history dtps | awk '/deployed/ { found = $1 } END { print found }')
    say "release of ${2:-local}, after revision $before"
    if in_stages "${2:-local}" && smoke; then say "released"; exit 0; fi
    # The structure of the databases stays: it fits both versions (Blueprint 3.10)
    say "the release is bad. Going back to revision $before"
    kubectl -n dtps-app get pods | grep -v "Completed\| Running " | head -20 || true
    back_to "$before"
    smoke; say "back at the version before"; exit 1
    ;;
  smoke) smoke; say "usable" ;;
  watch)
    end=$((SECONDS + ${2:-600})) good=0 bad=0
    while [ $SECONDS -lt $end ]; do
      if why=$(smoke 2>&1); then good=$((good + 1)); else bad=$((bad + 1)); say "$why"; fi
      # Each round asks ten things. Two bad rounds are more than the error budget of a day
      if [ $bad -ge 2 ]; then
        say "too much fails"
        [ -z "${3:-}" ] || { back_to "$3"; smoke; say "back at revision $3"; }
        exit 1
      fi
      sleep 5
    done
    say "$good good rounds, $bad bad"
    ;;
  revision) helm -n dtps-app history dtps | awk '/deployed/ { found = $1 } END { print found }' ;;
  tester)
    [ "$(environment)" = staging ] || { echo "tests enter only in staging"; exit 1; }
    load dtps-dev:local
    sources=$(for s in "${services[@]}"; do
      files="dtps_database_url dtps_redis_url"; [ "$s" != reconciliation ] || files="$files dtps_ledger_database_url dtps_transaction_database_url"
      printf '{ secret: { name: dtps-%s, items: [' "$s"
      for f in $files; do printf '{ key: %s, path: %s/%s }, ' "$f" "$s" "$f"; done
      printf '] } }, '
    done)
    kubectl apply -f - >/dev/null <<END
apiVersion: v1
kind: Pod
metadata:
  name: tester
  namespace: dtps-app
  labels: { app: tester, dtps/tester: "true", dtps/postgres: "true", dtps/redis: "true", dtps/kafka: "true", dtps/topics: "true", dtps/mail: "true", dtps/storage: "true", dtps/monitoring: "true"$(printf ', dtps/calls-%s: "true"' "${services[@]}") }
spec:
  automountServiceAccountToken: false
  terminationGracePeriodSeconds: 1
  securityContext: { runAsNonRoot: true, runAsUser: 10001, runAsGroup: 10001, fsGroup: 10001, seccompProfile: { type: RuntimeDefault } }
  containers:
    - name: tester
      image: dtps-dev:local
      command: [sleep, infinity]
      env: [{ name: DTPS_ORIGIN, value: "https://localhost:8443" }, { name: PYTHONPATH, value: "/source/tests:/source/tools/invariant-checker:/source/shared/dtps-kit/src" }, { name: HOME, value: /tmp }]
      resources: { limits: { memory: 1Gi } }
      securityContext: { allowPrivilegeEscalation: false, capabilities: { drop: [ALL] } }
      volumeMounts: [{ name: work, mountPath: /work }, { name: source, mountPath: /source }, { name: secrets, mountPath: /secrets }]
    - name: k6
      image: $(image K6_IMAGE)
      command: [sleep, infinity]
      resources: { limits: { memory: 1536Mi } }
      securityContext: { allowPrivilegeEscalation: false, capabilities: { drop: [ALL] } }
      volumeMounts: [{ name: work, mountPath: /work }]
  volumes:
    - { name: work, emptyDir: {} }
    - { name: source, emptyDir: {} }
    - name: secrets
      projected: { defaultMode: 0440, sources: [$sources{ secret: { name: dtps-topics, items: [{ key: passwords.json, path: topics/passwords.json }] } }, { secret: { name: dtps-identity-setup, items: [{ key: dtps_admin_password, path: identity-setup/dtps_admin_password }] } }] }
END
    kubectl -n dtps-app wait --for=condition=Ready pod/tester --timeout=180s >/dev/null
    git ls-files -z tests tools shared pyproject.toml docs/runbooks infrastructure/monitoring/dashboards | xargs -0 tar -cf - | kubectl -n dtps-app exec -i tester -c tester -- tar -xf - -C /source
    ;;
  kubectl) shift; kubectl "$@" ;;
  down) kind delete cluster --name "$name" --kubeconfig "$KUBECONFIG" ;;
  *) sed -n '2,12p' "$0"; exit 2 ;;
esac
