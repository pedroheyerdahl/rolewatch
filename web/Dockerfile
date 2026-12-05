# syntax=docker/dockerfile:1
# CI supplies the runner's npm downloads as this build context.
FROM scratch AS npm-downloads

FROM node:22-alpine AS build
WORKDIR /app
COPY package*.json ./
COPY --from=npm-downloads / /root/.npm/_cacache/
RUN npm ci --no-audit --prefer-offline \
    && rm -rf /root/.npm/_cacache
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
