"""Modelo de auditoria de login e bloqueio por IP (rate limiting)."""
from datetime import datetime, timedelta

from app.models.database import db


def _limites() -> dict:
    """Lê os limites do rate limit do config.toml [security] (com fallback).

    Diferente de constantes estáticas, permite ajustar 5 falhas / 15 min
    sem editar código — basta adicionar em config/config.toml:

        [security]
        login_max_tentativas = 5
        login_janela_segundos = 900
        login_bloqueio_segundos = 900
    """
    from config.config import Config
    sec = Config.config_data.get('security', {}) if Config.config_data else {}
    return {
        'max_tentativas': max(1, int(sec.get('login_max_tentativas', 5))),
        'janela_segundos': max(1, int(sec.get('login_janela_segundos', 15 * 60))),
        'bloqueio_segundos': max(1, int(sec.get('login_bloqueio_segundos', 15 * 60))),
    }


class LoginAuditoria(db.Model):
    """Controle de tentativas de login por IP (anti força-bruta).

    Uma linha por IP. Armazena contagem de falhas consecutivas, a janela
    da primeira falha e quando o IP fica bloqueado (None = desbloqueado).
    """

    __tablename__ = 'login_auditoria'

    id = db.Column(db.Integer, primary_key=True)
    ip = db.Column(db.String(45), nullable=False, unique=True, index=True)
    tentativas = db.Column(db.Integer, nullable=False, default=0)
    primeira_tentativa = db.Column(db.DateTime, nullable=True)
    bloqueado_ate = db.Column(db.DateTime, nullable=True)

    # Limites padrão (configuráveis em config.toml [security])
    MAX_TENTATIVAS = 5
    JANELA_SEGUNDOS = 15 * 60           # 15 minutos de janela
    BLOQUEIO_SEGUNDOS = 15 * 60         # 15 minutos de bloqueio

    # ------------------------------------------------------------------
    @classmethod
    def verificar_bloqueio(cls, ip: str) -> bool:
        """True se o IP está bloqueado no momento."""
        if not ip:
            return False
        reg = cls.query.filter_by(ip=ip).first()
        if reg and reg.bloqueado_ate and reg.bloqueado_ate > datetime.now():
            return True
        return False
    # ------------------------------------------------------------------
    @classmethod
    def registrar_falha(cls, ip: str) -> dict:
        """Registra uma falha de login e retorna o estado pós-falha.

        Retorna dict: {'bloqueado': bool, 'tentativas': int,
        'restantes': int, 'bloqueado_ate': datetime|None}
        """
        limites = _limites()
        max_tentativas = limites['max_tentativas']
        janela_segundos = limites['janela_segundos']
        bloqueio_segundos = limites['bloqueio_segundos']

        if not ip:
            return {'bloqueado': False, 'tentativas': 0, 'restantes': 0, 'bloqueado_ate': None}

        reg = cls.query.filter_by(ip=ip).first()
        agora = datetime.now()

        if reg is None:
            reg = cls(ip=ip, tentativas=0, primeira_tentativa=agora)
            db.session.add(reg)

        # Se o bloqueio atual já expirou, resetar a janela
        if reg.bloqueado_ate and reg.bloqueado_ate <= agora:
            reg.bloqueado_ate = None
            reg.tentativas = 0
            reg.primeira_tentativa = agora

        # Se a janela passou sem atingir o limite, resetar
        if reg.primeira_tentativa and (agora - reg.primeira_tentativa) > timedelta(seconds=janela_segundos):
            reg.tentativas = 0
            reg.primeira_tentativa = agora

        reg.tentativas += 1

        if reg.tentativas >= max_tentativas:
            reg.bloqueado_ate = agora + timedelta(seconds=bloqueio_segundos)
            db.session.commit()
            return {
                'bloqueado': True,
                'tentativas': reg.tentativas,
                'restantes': 0,
                'bloqueado_ate': reg.bloqueado_ate,
            }

        db.session.commit()
        return {
            'bloqueado': False,
            'tentativas': reg.tentativas,
            'restantes': max_tentativas - reg.tentativas,
            'bloqueado_ate': None,
        }

    @classmethod
    def registrar_sucesso(cls, ip: str) -> None:
        """Limpa as tentativas de um IP após login bem-sucedido."""
        if not ip:
            return
        reg = cls.query.filter_by(ip=ip).first()
        if reg:
            reg.tentativas = 0
            reg.primeira_tentativa = None
            reg.bloqueado_ate = None
            db.session.commit()

    @classmethod
    def liberar_bloqueio(cls, ip: str) -> None:
        """Libera manualmente o bloqueio de um IP."""
        if not ip:
            return
        reg = cls.query.filter_by(ip=ip).first()
        if reg:
            reg.bloqueado_ate = None
            reg.tentativas = 0
            reg.primeira_tentativa = None
            db.session.commit()