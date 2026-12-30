# The web app, built, and Caddy to serve it and to be the one door into the stack.
FROM node:22-alpine AS build
WORKDIR /web
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
ARG VITE_OIDC_AUTHORITY
RUN VITE_OIDC_AUTHORITY="$VITE_OIDC_AUTHORITY" npm run build

FROM caddy:2.10
COPY --from=build /web/dist /srv
