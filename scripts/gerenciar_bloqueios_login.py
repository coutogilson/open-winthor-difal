"""
Gerenciamento do rate limit / bloqueio de login por IP (SQLite).

Permite LISTAR os registros de tentativas e LIBERAR o bloqueio de um IP
(ou de todos) — útil quando o operador é bloqueado por engano ou após
falhas de sistema do Oracle (as quais agora NÃO contam como tentativa).

Uso:
    python scripts/gerenciar_bloqueios_login.py listar
    python scripts/gerenciar_bloqueios_login.py listar --ip 177.100.20.30
    python scripts/gerenciar_bloqueios_login.py liberar --ip 177.100.20.30
    python scripts/gerenciar_bloqueios_login.py liberar --todos

    (sem argumento = ajuda)
"""
import argparse
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app  # noqa: E402
from app.models.database import db  # noqa: E402
from app.models.login_auditoria import LoginAuditoria  # noqa: E402


def _fmt_dt(dt) -> str:
    """Formata datetime para exibição amigável."""
    if dt is None:
        return '-'
    try:
        return dt.strftime('%d/%m/%Y %H:%M:%S')
    except Exception:
        return str(dt)


def _listar(ip: str = None) -> None:
    """Lista os registros de tentativas/bloqueios (filtro opcional por IP)."""
    q = LoginAuditoria.query
    if ip:
        q = q.filter(LoginAuditoria.ip.like(f'%{ip}%'))
    registros = q.order_by(LoginAuditoria.ip).all()

    if not registros:
        print('Nenhum registro de tentativa de login encontrado.')
        return

    print(f'{"IP":<36} {"Falhas":<8} {"1a Falha":<20} {"Bloqueado até":<20}')
    print('-' * 84)
    for reg in registros:
        print(f'{reg.ip:<36} {reg.tentativas:<8} {_fmt_dt(reg.primeira_tentativa):<20} {_fmt_dt(reg.bloqueado_ate):<20}')


def _liberar(ip: str = None, todos: bool = False) -> None:
    """Libera o bloqueio de um IP (ou de todos)."""
    if not todos and not ip:
        print('Informe --ip OU --todos.')
        sys.exit(2)

    if todos:
        registros = LoginAuditoria.query.all()
    else:
        registros = LoginAuditoria.query.filter(LoginAuditoria.ip.like(f'%{ip}%')).all()

    if not registros:
        print('Nenhum registro encontrado para liberar.')
        return

    for reg in registros:
        reg.bloqueado_ate = None
        reg.tentativas = 0
        reg.primeira_tentativa = None
        print(f'Liberado: {reg.ip}')

    db.session.commit()
    print(f'Total liberado: {len(registros)}')


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description='Inspeciona e libera bloqueios de login por IP (rate limit).'
    )
    parser.add_argument('acao', choices=['listar', 'liberar'], help='Ação a executar')
    parser.add_argument('--ip', default='', help='Filtro/liberação por IP (parcial aceito)')
    parser.add_argument('--todos', action='store_true', help='Liberar todos os bloqueios')
    args = parser.parse_args(argv)

    with create_app().app_context():
        if args.acao == 'listar':
            _listar(ip=args.ip or None)
        else:  # liberar
            _liberar(ip=args.ip or None, todos=args.todos)
    return 0


if __name__ == '__main__':
    sys.exit(main())