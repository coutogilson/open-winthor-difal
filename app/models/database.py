"""Base do SQLAlchemy - instância compartilhada do banco."""
from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()