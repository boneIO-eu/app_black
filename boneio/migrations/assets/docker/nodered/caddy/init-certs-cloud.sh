#!/bin/sh
# Script for Caddy with cloud wildcard SSL certificate (PWA mode)
# FIXED: Removed deprecated 'burst'/'interval' options for newer Caddy versions.

# The two ports come from the project's .env, which the application writes,
# and are pasted into the Caddyfile below. Anything but digits would be
# configuration of the caller's choosing for a Caddy that runs as root in
# here, so it is replaced by the default.
case "${WEB_PORT:-}" in ''|*[!0-9]*) WEB_PORT=8090 ;; esac
case "${PUBLIC_HTTPS_PORT:-}" in ''|*[!0-9]*) PUBLIC_HTTPS_PORT=8443 ;; esac

HOSTNAME_FILE="/data/last_hostname"
CURRENT_HOSTNAME="${HOST_HOSTNAME:-$(cat /etc/host_hostname 2>/dev/null || hostname)}"

echo "Current hostname: $CURRENT_HOSTNAME"
echo "Cloud mode: wildcard SSL cert for *.black.boneio.app"

# Check if hostname changed (for self-signed cert regeneration)
if [ -f "$HOSTNAME_FILE" ]; then
    LAST_HOSTNAME=$(cat "$HOSTNAME_FILE")
    if [ "$LAST_HOSTNAME" != "$CURRENT_HOSTNAME" ]; then
        echo "Hostname changed from $LAST_HOSTNAME to $CURRENT_HOSTNAME"
        echo "Removing old self-signed certificates..."
        rm -rf /data/caddy/certificates/local/*
        rm -rf /data/caddy/pki/*
        rm -rf /config/caddy/*
    fi
else
    echo "First run on this device, clearing any existing certificates..."
    rm -rf /data/caddy/certificates/local/*
    rm -rf /data/caddy/pki/*
    rm -rf /config/caddy/*
fi

echo "$CURRENT_HOSTNAME" > "$HOSTNAME_FILE"

# Check if wildcard cert exists
if [ -f "/data/ssl/fullchain.pem" ] && [ -f "/data/ssl/privkey.pem" ]; then
    echo "Wildcard SSL certificate found, enabling PWA HTTPS block"
    CLOUD_BLOCK="
# HTTPS with wildcard cert for PWA (*.black.boneio.app)
*.black.boneio.app {
        tls /data/ssl/fullchain.pem /data/ssl/privkey.pem

        handle_errors {
                @502-504 expression {err.status_code} >= 502 && {err.status_code} <= 504
                handle @502-504 {
                        root * /srv
                        rewrite * /502.html
                        file_server
                }
        }

        handle /nodered-status {
                header Content-Type application/json
                header X-NodeRed-Available \"true\"
                header Access-Control-Expose-Headers \"X-NodeRed-Available\"
                respond \`{\"available\": true}\` 200
        }

        handle /nodered/* {
                reverse_proxy node-red:1880 {
                        header_up X-Forwarded-Proto {scheme}
                        header_down X-NodeRed-Available \"true\"
                }
        }

        handle {
                reverse_proxy host.docker.internal:${WEB_PORT:-8090} {
                        header_up X-Forwarded-Proto {scheme}
                }
        }
}
"
else
    echo "WARNING: Wildcard SSL certificate not found at /data/ssl/"
    echo "PWA HTTPS block will not be enabled until certificate is downloaded"
    CLOUD_BLOCK=""
fi

# Generate Caddyfile
cat > /tmp/Caddyfile << EOF
{
        # Six months, not the twelve hours Caddy defaults to — see the
        # non-cloud script. The intermediate has to outlive the leaves.
        pki {
                ca local {
                        intermediate_lifetime 365d
                }
        }
        # Global options - empty for internal issuer
}

# HTTP - serve directly
:80 {
        # Redirect to HTTPS. This port used to serve the panel in the clear —
        # the login form, the token it hands back, and a configuration carrying
        # passwords. The port is substituted by this shell as the file is
        # written: Caddy only sees 443 from inside the container, while the
        # host publishes it as 8443.
        redir https://{host}:${PUBLIC_HTTPS_PORT:-8443}{uri}
}

${CLOUD_BLOCK}

# HTTPS with self-signed certificate (catch-all for hostname and IP access)
https:// {
        tls {
                issuer internal {
                        lifetime 180d
                }
                on_demand
        }

        handle_errors {
                @502-504 expression {err.status_code} >= 502 && {err.status_code} <= 504
                handle @502-504 {
                        root * /srv
                        rewrite * /502.html
                        file_server
                }
        }

        handle /nodered-status {
                header Content-Type application/json
                header X-NodeRed-Available "true"
                header Access-Control-Expose-Headers "X-NodeRed-Available"
                respond \`{"available": true}\` 200
        }

        handle /nodered/* {
                reverse_proxy node-red:1880 {
                        header_up X-Forwarded-Proto {scheme}
                        header_down X-NodeRed-Available "true"
                }
        }

        handle {
                reverse_proxy host.docker.internal:${WEB_PORT:-8090} {
                        header_up X-Forwarded-Proto {scheme}
                }
        }
}
EOF

# Start Caddy with generated config
exec caddy run --config /tmp/Caddyfile --adapter caddyfile
