# Frontend dev server (Vite) for docker-compose.
#
# Build: docker build -f web.Dockerfile -t dubverse-web:dev .
# The production bundle is built by `npm run build` and served from a CDN — see docs/DEPLOYMENT.md.

FROM node:22-slim AS base
ENV NODE_ENV=development
WORKDIR /app

COPY package.json package-lock.json ./
RUN npm ci --ignore-scripts

COPY . .

# Run as the unprivileged `node` user that the base image already provides.
RUN chown -R node:node /app
USER node

EXPOSE 5173
# --host 0.0.0.0 so the dev server is reachable from outside the container.
CMD ["npm", "run", "dev", "--", "--host", "0.0.0.0", "--port", "5173"]
