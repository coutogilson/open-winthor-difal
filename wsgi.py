"""Servidor WSGI de produção — Waitress atrás de um proxy com HTTPS.

Uso:
    python wsgi.py

Lê do ambiente (o `.env` já é carregado por ``config.config``):

- ``SERVE_HOST``  — padrão 127.0.0.1 (NÃO exponha o Waitress diretamente);
- ``SERVE_PORT``  — padrão 8001;
- ``SERVE_THREADS`` — padrão 8.

O ``ProxyFix`` é obrigatório atrás de proxy: sem ele o Flask não enxerga o
``X-Forwarded-Proto`` e ``request.is_secure`` fica falso, o que desliga o
cookie ``Secure`` da sessão (e o login entra em loop de redirect em HTTPS).
Ele confia em **um** proxy — ajuste ``x_for``/``x_proto`` se houver mais de
um salto entre o navegador e este processo.
"""
import os

from waitress import serve
from werkzeug.middleware.proxy_fix import ProxyFix

from app import create_app
from app.services.scheduler_service import SchedulerService

HOST = os.getenv('SERVE_HOST', '127.0.0.1')
PORT = int(os.getenv('SERVE_PORT', '8001'))
THREADS = int(os.getenv('SERVE_THREADS', '8'))

app = create_app()

app.wsgi_app = ProxyFix(
    app.wsgi_app, x_for=1, x_proto=1, x_host=1
)

# Um único processo: o scheduler roda aqui (não há reloader, então não há
# o risco de dois schedulers, que existe no `run.py` em modo debug).
SchedulerService(app)

if __name__ == '__main__':
    print(f'WinGNRE em http://{HOST}:{PORT} ({THREADS} threads) — scheduler ativo')
    serve(app, host=HOST, port=PORT, threads=THREADS)
