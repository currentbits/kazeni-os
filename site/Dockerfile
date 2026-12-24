# The website in a small web server. Build it from the root of the repository:
#   docker build -f site/Dockerfile -t kazeni-site .
FROM python:3.13-alpine AS build
WORKDIR /src
COPY . .
RUN python3 site/build.py && python3 site/check.py

FROM caddy:2-alpine
RUN apk upgrade --no-cache
COPY site/Caddyfile /etc/caddy/Caddyfile
COPY --from=build /src/out/site /srv
USER 65534:65534
EXPOSE 8080
