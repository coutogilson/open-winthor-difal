"""Aplicação Flask principal - WinGNRE (DIFAL e FCP)."""
import os

from flask import Flask, redirect, url_for, request, render_template, session

from app.models.database import db
from config.config import Config


def create_app(seed_verbose: bool = False):
    """Factory da aplicação Flask.

    Args:
        seed_verbose: se True, imprime no console o progresso da criação
            dos dados padrão (fornecedores/parâmetros). Usado pelo
            ``scripts/inicializar_banco.py``; no ``run.py`` permanece
            silencioso.
    """
    app = Flask(__name__)
    app.config.from_object('config.config.Config')

    # Garantir que a pasta do SQLite exista. Em clone novo o `data/` NÃO vem no
    # git (está no .gitignore) e o `db.create_all()` abaixo falha com
    # "unable to open database file" — o primeiro `python run.py` tem de subir.
    _uri = app.config.get('SQLALCHEMY_DATABASE_URI') or ''
    if _uri.startswith('sqlite:///'):
        _pasta = os.path.dirname(_uri.replace('sqlite:///', '', 1))
        if _pasta:
            os.makedirs(_pasta, exist_ok=True)

    # Template SEMPRE relido do disco. Sem isto o processo guarda o template em
    # memória e o CSS/JS (estáticos, lidos do disco a cada requisição) passam a
    # ser mais novos que o HTML — e a tela QUEBRA: o CSS novo não conhece as
    # classes que o HTML velho ainda usa. Aconteceu em 19/10/2026 nos dois
    # projetos, ao conferir a tela de entrada sem reiniciar o serviço.
    app.config['TEMPLATES_AUTO_RELOAD'] = True

    # Inicializar extensões
    db.init_app(app)

    # Proteção CSRF global (Flask-WTF) — valida token em todos os POST.
    # O CSRFProtect é registrado ANTES do before_request de login para que
    # o erro 400 de CSRF seja tratado de forma consistente.
    from flask_wtf.csrf import CSRFProtect
    csrf = CSRFProtect(app)

    # Tratamento de erro de CSRF: para requisições AJAX (JSON) retorna 400
    # com mensagem JSON; para navegação normal, uma mensagem amigável.
    from flask import jsonify

    @app.errorhandler(400)
    def _tratar_erro_400(e):
        """Erro 400 genérico — inclui falha de CSRF (Flask-WTF lança 400)."""
        if request.path.startswith('/api') or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify({'erro': 'Requisição inválida ou token CSRF ausente/expirado. Recarregue a página e tente novamente.'}), 400
        return render_template('erro.html', codigo=400, mensagem='Requisição inválida ou token CSRF ausente/expirado. Recarregue a página e tente novamente.'), 400

    # Criar tabelas (modelos importados aqui)
    with app.app_context():
        from app.models.nota_fiscal import NotaFiscal, NotaProduto
        from app.models.guia_gnre import GuiaGNRE, GuiaNotaVinculo
        from app.models.lancamento import LancamentoWinthor
        from app.models.configuracao import FornecedorUF, ParametroLancamento, FilialUF, FilialDados
        from app.models.login_auditoria import LoginAuditoria
        db.create_all()

        # Colunas criadas depois da primeira versão da tabela: `create_all()`
        # não altera tabela existente e o SQLite de produção é preservado pelo
        # deploy — sem esta migração idempotente o SELECT da tela falharia
        # (no such column). Ver app/services/migracoes_schema.py.
        from app.services.migracoes_schema import aplicar_migracoes
        colunas_novas = aplicar_migracoes()
        if colunas_novas and seed_verbose:
            print(f"Migracao de schema aplicada: {', '.join(colunas_novas)}")

        # Inserir dados padrão (parâmetros + fornecedores SEFAZ por UF)
        from app.services.seed_service import inicializar_dados_padrao
        inicializar_dados_padrao(verbose=seed_verbose)

    # Registrar blueprints
    from app.routes.auth import auth_bp
    from app.routes.dashboard import dashboard_bp
    from app.routes.guias import guias_bp
    from app.routes.notas import notas_bp
    from app.routes.configuracao import config_bp
    from app.routes.integracao import integracao_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(dashboard_bp)
    app.register_blueprint(guias_bp, url_prefix='/guias')
    app.register_blueprint(notas_bp, url_prefix='/notas')
    app.register_blueprint(config_bp)
    app.register_blueprint(integracao_bp)

    # Expor usuario_atual() para todos os templates
    from app.services.auth_service import usuario_atual, esta_logado
    app.jinja_env.globals['usuario_atual'] = usuario_atual

    # Expor a versão do app (bump) para todos os templates
    from app.version import __version__
    app.jinja_env.globals['app_version'] = __version__

    # Filtro para formatar valores como moeda brasileira (R$ 1.234,56)
    @app.template_filter('brl')
    def _filtro_brl(valor):
        try:
            return f"R$ {float(valor or 0):,.2f}".replace(',', 'X').replace('.', ',').replace('X', '.')
        except (TypeError, ValueError):
            return 'R$ 0,00'

    # ------------------------------------------------------------------
    # Cookie Secure dinâmico (por requisição)
    # ------------------------------------------------------------------
    @app.before_request
    def _ajustar_cookie_secure():
        """Define a flag Secure do cookie de sessão conforme o protocolo real.

        O Flask usa ``app.config['SESSION_COOKIE_SECURE']`` no momento de
        salvar a sessão (save_session). Definir ``session.cookie_secure``
        aqui NÃO teria efeito — por isso alteramos a própria config:

        - HTTPS (produção atrás do IIS/ARR + ProxyFix, X-Forwarded-Proto=https):
          ``request.is_secure`` é True → cookie com Secure (exigido em HTTPS).
        - HTTP (desenvolvimento local/rede interna, ex.:
          http://192.168.0.10:5000): ``request.is_secure`` é False → cookie
          SEM Secure. Caso contrário o navegador descartaria o cookie e o
          login entraria em loop de redirect (/login?next=/).

        Observação: em produção (Waitress) o único canal é HTTPS vindo do
        IIS/ARR (redirect HTTP→HTTPS), então não há risco de uma requisição
        HTTP concorrente "rebaixar" a flag — todas as requisições chegam
        com is_secure=True.
        """
        app.config['SESSION_COOKIE_SECURE'] = request.is_secure

    @app.before_request
    def _ajustar_duracao_sessao_permanente():
        """Reaplica a duração de 24h a cada requisição de sessão logada.

        ``app.permanent_session_lifetime`` é lido no SAVE da sessão; manter o
        valor explícito aqui evita que uma mudança pontual em runtime (ex.:
        teste que mexe no config) deixe o cookie com validade diferente da
        configurada em ``Config.PERMANENT_SESSION_LIFETIME`` (24 horas de
        inatividade, renovadas a cada atividade).
        """
        if session.permanent:
            app.permanent_session_lifetime = Config.PERMANENT_SESSION_LIFETIME

    # Controlar acesso global - exige login em todas as rotas,
    # exceto nas rotas públicas (login, static, health).
    ROTAS_PUBLICAS = {
        'auth.login',
        'auth.logout',
        # Entrada padrão do parque: checagem silenciosa, confirmação e troca
        # acontecem antes de existir sessão local.
        'auth_hub.verificar',
        'auth_hub.confirmar',
        'auth_hub.trocar',
        'static',
        'health',
    }

    @app.before_request
    def _exigir_login():
        """Redireciona para /login quando não autenticado."""
        if request.endpoint in ROTAS_PUBLICAS:
            return None
        if request.path.startswith('/static'):
            return None
        if not esta_logado():
            return redirect(url_for('auth.login', next=request.path))
        return None

    # ------------------------------------------------------------------
    # Security Headers (mitigação X-Frame-Options, MIME sniffing, etc.)
    # ------------------------------------------------------------------
    @app.after_request
    def _aplicar_security_headers(response):
        """Adiciona cabeçalhos de segurança em todas as respostas."""
        response.headers.setdefault('X-Frame-Options', 'DENY')
        response.headers.setdefault('X-Content-Type-Options', 'nosniff')
        response.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
        # Baseline do parque (docs/seguranca-cabecalhos.md): o WinGNRE não usa
        # câmera, microfone, geolocalização nem pagamento no navegador.
        response.headers.setdefault(
            'Permissions-Policy',
            "camera=(), geolocation=(), microphone=(), payment=(), usb=()",
        )
        # O HSTS do `web.config` não estava em vigor no securityheaders de
        # 08/12/2026. Mandar também pela aplicação fecha essa lacuna sem
        # depender da cópia do IIS estar atualizada.
        response.headers.setdefault(
            'Strict-Transport-Security', 'max-age=31536000'
        )
        # CSP baseline: permite CDNs (Bootstrap/jQuery/FontAwesome) e
        # 'unsafe-inline' apenas para os scripts/style inline já existentes
        # no projeto. Poderá ser endurecida em etapa futura.
        response.headers.setdefault(
            'Content-Security-Policy',
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline' "
            "https://code.jquery.com https://cdn.jsdelivr.net "
            "https://cdnjs.cloudflare.com; "
            "style-src 'self' 'unsafe-inline' "
            "https://cdn.jsdelivr.net https://cdnjs.cloudflare.com; "
            "font-src 'self' data: https://cdnjs.cloudflare.com; "
            "img-src 'self' data:; "
            "connect-src 'self'; "
            "frame-ancestors 'none'; "
            "base-uri 'self'; "
            "object-src 'none'"
        )
        # Evita cache de respostas que contenham dados sensíveis
        if request.path.startswith('/static'):
            pass  # assets podem ser cacheados normalmente
        else:
            response.headers.setdefault('Cache-Control', 'no-store, no-cache, must-revalidate, max-age=0')
            response.headers.setdefault('Pragma', 'no-cache')
        return response

    # Rota para healthcheck
    @app.route('/health')
    def health():
        return {'status': 'ok', 'service': 'WinGNRE', 'product': 'WinGNRE — DIFAL e FCP'}

    return app
