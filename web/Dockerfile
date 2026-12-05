FROM node:22-alpine AS build
WORKDIR /app
COPY package*.json ./
RUN npm ci --no-audit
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
