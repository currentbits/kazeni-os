# A small web server for a package source. The source itself is not in the image, so a new release needs no new image:
#   docker build -t kazeni-packages packaging/source-server
#   docker run --rm -p 127.0.0.1:8080:8080 -v ~/kazeni-packages:/srv:ro kazeni-packages
FROM caddy:2-alpine
RUN apk upgrade --no-cache
COPY Caddyfile /etc/caddy/Caddyfile
USER 65534:65534
EXPOSE 8080
