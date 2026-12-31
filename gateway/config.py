"""Settings, read once from the environment. Nothing secret has a default that would work in production."""

import os
import secrets

NANO = 1_000_000_000  # money is stored as whole nano-dollars, so nothing is ever rounded by a float

SITE = os.environ.get("SITE_NAME", "Working Title")
BASE_URL = os.environ.get("BASE_URL", "http://localhost:8000")
DB_PATH = os.environ.get("DB_PATH", "gateway.db")
MEDIA_DIR = os.environ.get("MEDIA_DIR", "media")
SECURE_COOKIES = os.environ.get("SECURE_COOKIES", "1") == "1"

# Signs upload links, file links and webhooks. Each use signs different text, so a signature made for one
# never works for another. Without a setting it's random, and every old link stops working at a restart.
SIGNING_SECRET = os.environ.get("SIGNING_SECRET") or secrets.token_hex(32)

SIGNUP_CREDIT = NANO  # $1 of play money: every supplier in this repository is simulated
PLATFORM_DAILY_CAP = 50 * NANO  # what all customers together may spend in a day
ASK_ABOVE_USD = 0.25  # an agent has to tell the user the price of anything dearer before it starts
