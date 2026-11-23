"""Blueprint de autenticação (login/logout).

Edição OSS: sem o SSO do portal corporativo. O login é o do próprio sistema,
validado contra o cadastro de usuários do ERP Winthor.
"""
from datetime import datetime

from flask import Blueprint, render_template, request, redirect, url_for, flash

from app.models.login_auditoria import LoginAuditoria
from app.services.auth_service import (
    AuthService,
    AutenticacaoIndisponivelError,
    login_usuario,
    logout_usuario,
    usuario_atual,
)
from app.services.logger_setup import get_logger

logger = get_logger('auth', arquivo='app')

auth_bp = Blueprint('auth', __name__)


def ip_cliente() -> str:
    """Retorna o IP real do cliente.

    Atrás de proxy reverso (ProxyFix), ``request.remote_addr`` já é o IP real
    vindo do ``X-Forwarded-For``. Como fallback, lê o cabeçalho diretamente.
    """
    ip = request.headers.get('X-Forwarded-For', '')
    if ip:
        # X-Forwarded-For pode trazer vários IPs: "cliente, proxy1, proxy2"
        return ip.split(',')[0].strip()
    return request.remote_addr or ''


def registrar_auditoria(usuario: str, ip: str, sucesso: bool):
    """Grava uma tentativa de login no log (sem senha)."""
    try:
        if sucesso:
            logger.info('Login OK | usuario=%s | ip=%s', usuario, ip)
        else:
            logger.warning(
                'Falha de login | usuario=%s | ip=%s | hora=%s',
                usuario or '(vazio)', ip, datetime.now().isoformat()
            )
    except Exception:
        pass  # auditoria nunca derruba o fluxo de login


def destino_seguro(valor: str) -> str:
    """Aceita só caminho local como ``next`` do login.

    Aceitar o valor cru transformaria o login em trampolim para outro site
    (open redirect). Só vale caminho absoluto começando com uma barra e que
    não seja protocolo-relativo (``//host``).
    """
    valor = (valor or '').strip()
    if not valor.startswith('/') or valor.startswith('//'):
        return ''
    return valor


def _render_login(**extra):
    """Renderiza a tela de entrada.

    ``abrir_direto`` só importa quando o formulário pode estar fechado; aqui a
    tela mostra sempre o formulário, por isso o parâmetro existe apenas para
    manter a assinatura estável.
    """
    contexto = {'abrir_direto': request.method == 'POST'}
    contexto.update(extra)
    return render_template('auth/login.html', **contexto)


@auth_bp.route('/login', methods=['GET', 'POST'])
def login():
    """Tela de login e processamento das credenciais."""
    if usuario_atual():
        return redirect(url_for('dashboard.index'))

    ip = ip_cliente()

    if request.method == 'POST':
        usuariodb = request.form.get('usuariodb', '')
        senha = request.form.get('senha', '')

        # Rate limit: bloqueio por IP (anti força-bruta)
        if LoginAuditoria.verificar_bloqueio(ip):
            reg = LoginAuditoria.query.filter_by(ip=ip).first()
            ate = reg.bloqueado_ate.strftime('%d/%m/%Y %H:%M') if reg and reg.bloqueado_ate else 'mais tarde'
            registrar_auditoria(usuariodb, ip, False)
            flash(
                f'Bloqueado temporariamente por excesso de tentativas. '
                f'Tente novamente após {ate}.',
                'danger'
            )
            return _render_login()

        try:
            dados = AuthService.autenticar_usuario(usuariodb, senha)
        except AutenticacaoIndisponivelError as e:
            # Erro de SISTEMA (conexão/query Oracle): NÃO é senha errada.
            # Não conta como tentativa de força bruta, não bloqueia o IP.
            logger.warning(
                'Indisponibilidade na autenticação | ip=%s | motivo=%s',
                ip, e
            )
            flash(
                'Erro ao conectar ao sistema de validação (ERP). '
                'Verifique a disponibilidade do banco e tente novamente.',
                'warning'
            )
            return _render_login()

        if dados:
            # Sucesso: limpa o contador de falhas do IP
            LoginAuditoria.registrar_sucesso(ip)
            # "Manter conectado": torna a sessão permanente (validade ampliada
            # e cookie que sobrevive ao fechamento do navegador).
            manter_conectado = request.form.get('manter_conectado') in ('1', 'true', 'on')
            login_usuario(dados, manter_conectado=manter_conectado)
            registrar_auditoria(usuariodb, ip, True)
            next_url = (destino_seguro(request.args.get('next'))
                        or destino_seguro(request.form.get('next'))
                        or url_for('dashboard.index'))
            flash(f'Bem-vindo, {dados.get("nome", dados.get("usuariodb", ""))}!', 'success')
            return redirect(next_url)

        # Falha (credencial inválida): registra e verifica se atingiu o bloqueio
        estado = LoginAuditoria.registrar_falha(ip)
        registrar_auditoria(usuariodb, ip, False)
        if estado.get('bloqueado'):
            flash(
                'Muitas tentativas falhas. IP bloqueado temporariamente.',
                'danger'
            )
        else:
            restantes = estado.get('restantes', 0)
            msg = 'Usuário ou senha inválidos.'
            if restantes > 0 and restantes <= 3:
                msg += f' ({restantes} tentativa(s) restante(s))'
            flash(msg, 'danger')

    return _render_login()


@auth_bp.route('/logout', methods=['POST'])
def logout():
    """Encerra a sessão do usuário.

    **POST, e não GET:** com GET, qualquer página de terceiro derrubaria a
    sessão com uma simples requisição de imagem. O botão da barra lateral é um
    formulário com token CSRF pelo mesmo motivo.
    """
    usuario = usuario_atual()
    if usuario:
        registrar_auditoria(usuario.get('usuariodb', ''), ip_cliente(), True)

    logout_usuario()
    flash('Sessão encerrada.', 'info')
    return redirect(url_for('auth.login'))
