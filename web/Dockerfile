# syntax=docker/dockerfile:1
# CI seeds this stage with the runner's npm downloads.
FROM scratch AS npm-downloads

FROM node:22-alpine AS build
WORKDIR /app
COPY package*.json ./
RUN --mount=type=cache,id=rolewatch-npm,target=/root/.npm/_cacache,from=npm-downloads \
    npm ci --no-audit --prefer-offline
COPY . .
RUN npm run build \
    && rm -rf .next/cache/turbopack \
    && npm prune --omit=dev --no-audit

FROM node:22-alpine
WORKDIR /app
RUN apk add --no-cache nginx
COPY --from=build /app .
EXPOSE 3000
CMD ["node","start.cjs"]
