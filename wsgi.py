"""Production entrypoint.

    gunicorn wsgi:app                         # Linux
    waitress-serve --listen=0.0.0.0:5000 wsgi:app   # Windows

Select the config with the APP_ENV environment variable
(``development`` | ``production`` | ``testing``); defaults to production.
For local development:  flask --app wsgi run --debug
"""
import os

from werkzeug.middleware.proxy_fix import ProxyFix

from app import create_app
from app.config import config_by_name

config_name = os.environ.get("APP_ENV", "production")
app = create_app(config_by_name.get(config_name, config_by_name["production"]))

# In production the app runs behind an nginx reverse proxy. ProxyFix makes
# Flask trust the X-Forwarded-* headers nginx sets (one hop), so request.remote_addr
# is the real client IP and request.scheme reflects https. Harmless in local
# dev: with no proxy in front, those headers are absent and nothing is rewritten.
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)


if __name__ == "__main__":
    app.run(port=5000)
