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
RUN npm run build

FROM node:22-alpine
WORKDIR /app
RUN apk add --no-cache nginx
# The standalone build carries only the server files and packages the app uses.
COPY --from=build /app/.next/standalone ./
COPY --from=build /app/.next/static ./.next/static
COPY --from=build /app/public ./public
COPY --from=build /app/content ./content
COPY --from=build /app/start.cjs /app/nginx.conf ./
EXPOSE 3000
CMD ["node","start.cjs"]
