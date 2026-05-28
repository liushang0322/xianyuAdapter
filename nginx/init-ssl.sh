#!/bin/bash
set -e

DOMAIN="xianyu.lshang.top"
EMAIL="${CERTBOT_EMAIL:-admin@lshang.top}"

echo "==> Starting nginx with HTTP-only config..."
cp /etc/nginx/conf.d/default.conf /etc/nginx/conf.d/default.conf.bak

echo "==> Requesting SSL certificate for ${DOMAIN}..."
certbot certonly \
    --webroot \
    --webroot-path=/var/www/certbot \
    -d "${DOMAIN}" \
    --email "${EMAIL}" \
    --agree-tos \
    --non-interactive

echo "==> Switching nginx to SSL config..."
cp /etc/nginx/conf.d/ssl.conf /etc/nginx/conf.d/default.conf
nginx -s reload

echo "==> SSL setup complete! https://${DOMAIN}"
