"""Flask extension singletons.

Kept in their own module so models, blueprints and the app factory can all
import the same instances without creating circular imports.
"""
from flask_socketio import SocketIO
from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()

# Live updates for the Leads page (app/services/leads/realtime.py).
# Threading mode: runs under the Flask dev server and Gunicorn's threaded
# worker as they are; websockets go through simple-websocket, with long-polling
# as the fallback when a proxy doesn't pass them on.
socketio = SocketIO(async_mode="threading")
