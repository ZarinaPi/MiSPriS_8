import os

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
INSTANCE_DIR = os.path.join(BASE_DIR, 'instance')

os.makedirs(INSTANCE_DIR, exist_ok=True)

SQLALCHEMY_DATABASE_URI = (
    'sqlite:///' + os.path.join(INSTANCE_DIR, 'database.db')
)

SQLALCHEMY_TRACK_MODIFICATIONS = False

BOM_BASE_URL = os.environ.get("BOM_BASE_URL", "http://127.0.0.1:5001")
