# Frontend production image: the built SPA, served by an unprivileged nginx with the API proxied on
# the same origin (`/api/*` -> api:8787). Build: docker build -t dubverse-web:prod .

FROM node:22-slim AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --ignore-scripts
COPY . .
RUN npm run build

# Unprivileged variant: the process already runs as uid 101 and listens on 8080 (no root, no CAP_NET_BIND).
FROM nginxinc/nginx-unprivileged:1.27-alpine AS runtime
COPY --from=build /app/dist /usr/share/nginx/html
COPY deploy/nginx.conf /etc/nginx/conf.d/default.conf
USER 101
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --retries=3 CMD wget -q -O /dev/null http://127.0.0.1:8080/ || exit 1
# nginx-unprivileged ships its own entrypoint; declared explicitly so the image contract is obvious.
CMD ["nginx", "-g", "daemon off;"]
