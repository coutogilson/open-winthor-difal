"""Contrato da duração da sessão logada (24h de inatividade).

Pedido do usuário em 10/11/2026: "aumente o tempo de logout automático para
24h". Antes: o cookie comum era de sessão do navegador (morria ao fechar) e o
"manter conectado" valia 1 dia — e a entrada pelo SSO do SSO chamava
``login_usuario`` sem o parâmetro, ficando no cookie de sessão.

Agora toda sessão logada é permanente, com validade de 24h renovada a cada
requisição (``SESSION_REFRESH_EACH_REQUEST``).

Execução:
    python -m unittest tests.test_sessao_login -v
"""
import os
import sys
import unittest
from datetime import timedelta, timezone
from email.utils import parsedate_to_datetime
from http.cookies import SimpleCookie

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from flask import Flask, session  # noqa: E402

from app.services.auth_service import (  # noqa: E402
    esta_logado,
    login_usuario,
    logout_usuario,
)
from config.config import Config  # noqa: E402

USUARIO = {'usuariodb': 'COUTO', 'nome': 'Gilson Couto'}


class TestDuracaoDaSessao(unittest.TestCase):
    """A sessão logada vale 24h, com cookie permanente."""

    @classmethod
    def setUpClass(cls):
        app = Flask(__name__)
        app.config.from_object(Config)
        app.secret_key = 'teste-sessao-24h'

        @app.route('/entrar')
        def entrar():
            login_usuario(USUARIO)
            return 'ok'

        @app.route('/sair')
        def sair():
            logout_usuario()
            return 'ok'

        @app.route('/quem')
        def quem():
            return 'logado' if esta_logado() else 'anonimo'

        cls.app = app
        cls.cliente = app.test_client()

    def test_config_define_24h(self):
        self.assertEqual(Config.PERMANENT_SESSION_LIFETIME, timedelta(hours=24))
        self.assertEqual(Config.REMEMBER_ME_SESSION_LIFETIME, timedelta(hours=24))
        self.assertTrue(Config.SESSION_REFRESH_EACH_REQUEST)

    def test_login_deixa_a_sessao_permanente(self):
        with self.app.test_request_context('/entrar'):
            self.assertFalse(esta_logado())
            login_usuario(USUARIO)
            self.assertTrue(esta_logado())
            self.assertTrue(session.permanent)
            self.assertEqual(session['usuario']['usuariodb'], 'COUTO')

    def test_cookie_do_login_expira_em_24h(self):
        from datetime import datetime

        resposta = self.cliente.get('/entrar')
        cookie = SimpleCookie()
        cookie.load(resposta.headers.get('Set-Cookie', ''))
        nome = Config.SESSION_COOKIE_NAME
        self.assertIn(nome, cookie, 'login deveria gravar o cookie de sessão')
        self.assertTrue(
            cookie[nome]['expires'],
            'cookie de sessão do navegador não serve — precisa de validade (24h)',
        )
        expira = parsedate_to_datetime(cookie[nome]['expires'])
        if expira.tzinfo is None:
            expira = expira.replace(tzinfo=timezone.utc)
        restante = expira - datetime.now(timezone.utc)
        # O cookie vale ~24h a partir do login (tolerância de 5 min)
        self.assertAlmostEqual(restante.total_seconds() / 3600, 24, delta=5 / 60)

    def test_logout_encerra_a_sessao(self):
        self.cliente.get('/entrar')
        self.assertEqual(self.cliente.get('/quem').data, b'logado')
        self.cliente.get('/sair')
        self.assertEqual(self.cliente.get('/quem').data, b'anonimo')


if __name__ == '__main__':
    unittest.main(verbosity=2)
