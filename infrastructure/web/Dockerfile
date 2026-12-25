ARG NODE_IMAGE
ARG NGINX_IMAGE
FROM ${NODE_IMAGE} AS build
WORKDIR /workspace/apps
ENV CI=true
RUN npm install --global pnpm@12.30.1
COPY apps/package.json apps/pnpm-lock.yaml ./
RUN --mount=type=cache,id=pnpm,target=/pnpm-store pnpm install --frozen-lockfile --store-dir /pnpm-store
COPY shared/api-contracts /workspace/shared/api-contracts
COPY apps ./
RUN npm run generate && npm run types && OUT=/srv/web npm run build

FROM ${NGINX_IMAGE}
# Corrections that are newer than the image
RUN apk upgrade --no-cache
USER nginx
COPY infrastructure/web/nginx.conf /etc/nginx/nginx.conf
COPY --from=build /srv/web /srv/web
# The first program of the image edits its own configuration, which nobody may do here
ENTRYPOINT ["nginx", "-g", "daemon off;"]
