"""WSGI entry point for the whole suite: ``gunicorn wsgi:app``."""

import logging

from werkzeug.middleware.proxy_fix import ProxyFix

from osviz import create_app

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

app = create_app()
# Trust X-Forwarded-* and X-Forwarded-Prefix from the nginx proxy in front of us,
# so url_for() builds correct links when the suite is served under a sub-path.
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)
