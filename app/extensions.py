"""Flask extension singletons.

Kept in their own module so models, blueprints and the app factory can all
import the same instances without creating circular imports.
"""
from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()
