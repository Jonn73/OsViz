"""WSGI entry point: ``gunicorn wsgi:app``."""

import logging

from werkzeug.middleware.proxy_fix import ProxyFix

from octavia_viz import create_app

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

app = create_app()
# Trust X-Forwarded-* and X-Forwarded-Prefix from the nginx proxy in front of us.
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)
