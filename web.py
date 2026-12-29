"""The web app itself. Its pages are added by pages.py, manage.py and api.py."""
import mimetypes
import os
from flask import Flask

from config import MAX_UPLOAD_MB
from library import human_size


mimetypes.add_type("text/javascript", ".mjs")  # needed by the pdf.js viewer
app = Flask(__name__)
app.secret_key = os.urandom(24)
app.config["MAX_CONTENT_LENGTH"] = int(MAX_UPLOAD_MB * 1024 * 1024)


app.jinja_env.filters["size"] = human_size
