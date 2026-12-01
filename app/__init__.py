"""Flask 应用工厂。"""

from pathlib import Path

from flask import Flask

from . import db


def create_app(db_path=None):
    app = Flask(__name__)
    app.config["SECRET_KEY"] = "dev-secret-change-in-production"
    app.config["DB_PATH"] = Path(
        db_path or Path(__file__).resolve().parent.parent / "data" / "app.db")

    db.init_db(app)

    from .views import bp
    app.register_blueprint(bp)
    return app
