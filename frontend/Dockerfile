# Standalone UI build. Export with docker build --output frontend/dist frontend
FROM node:24-bookworm-slim AS build
WORKDIR /build
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY tsconfig.json index.html ./
COPY public/assistant.png public/logo.svg public/
COPY src/ src/
RUN npm run build

FROM scratch AS assets
COPY --from=build /build/dist/ /
