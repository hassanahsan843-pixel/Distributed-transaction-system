#!/usr/bin/env bash
# Puts the exact versions of kind and helm on a Linux machine of GitHub, after a check against the published sums
set -euo pipefail
kind=v0.33.0 helm=v4.3.3
cd "$(mktemp -d)"
curl -fsSL --retry 5 -o kind-linux-amd64 "https://github.com/kubernetes-sigs/kind/releases/download/$kind/kind-linux-amd64"
curl -fsSL --retry 5 "https://github.com/kubernetes-sigs/kind/releases/download/$kind/kind-linux-amd64.sha256sum" | sha256sum -c -
curl -fsSL --retry 5 -O "https://get.helm.sh/helm-$helm-linux-amd64.tar.gz"
curl -fsSL --retry 5 "https://get.helm.sh/helm-$helm-linux-amd64.tar.gz.sha256sum" | sha256sum -c -
tar -xzf "helm-$helm-linux-amd64.tar.gz"
sudo install kind-linux-amd64 /usr/local/bin/kind; sudo install linux-amd64/helm /usr/local/bin/helm
kind version; helm version --short; kubectl version --client
