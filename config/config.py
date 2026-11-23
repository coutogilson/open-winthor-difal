"""Configuração principal da aplicação Flask.

As credenciais sensíveis são carregadas com a seguinte prioridade:
1. Variáveis de ambiente (.env) — prioridade máxima
2. config/secrets.toml (fallback para credenciais Oracle)
3. config/config.toml (valores padrão, sem credenciais reais)
"""
import os
from datetime import timedelta

import toml
from dotenv import load_dotenv
from sqlalchemy import event
from sqlalchemy.engine import Engine

# Carregar variáveis de ambiente do .env (se existir)
load_dotenv()

# Caminhos
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(BASE_DIR, 'config', 'config.toml')
SECRETS_PATH = os.path.join(BASE_DIR, 'config', 'secrets.toml')


def _carregar_toml(caminho: str) -> dict:
    """Carrega um arquivo TOML. Retorna {} se o arquivo não existir.

    **Erro de sintaxe NÃO é engolido** (correção de 23/11/2026). Antes, um
    ``config.toml`` inválido caía no ``except`` e virava ``{}``: o processo
    subia com TODOS os valores nos padrões do código, sem avisar. Na prática
    isso trocava o banco SQLite (``data/gnre_integration.db`` -> ``data/gnre.db``),
    desligava a trava de envio e ignorava a receita/UFs configuradas — o
    operador só descobria pelo sintoma ("GNRE criada como pendente").

    Falhar aqui, com a linha e a dica do formato, é o comportamento seguro:
    um sistema fiscal não pode rodar com metade da configuração sem saber.
    """
    if not os.path.exists(caminho):
        return {}
    try:
        with open(caminho, 'r', encoding='utf-8') as f:
            return toml.load(f)
    except Exception as e:
        raise RuntimeError(
            f"Falha ao ler o arquivo de configuracao '{caminho}': {e}. "
            "Confira a sintaxe TOML — em especial os booleanos, que sao "
            "'true'/'false' em minusculas (nao 'True'/'False')."
        ) from e


def _booleano(valor, padrao: bool, chave: str) -> bool:
    """Converte um booleano de configuração sem o perigo de ``bool("false")``.

    ``bool("false")`` é ``True`` em Python. Se o operador escrever
    ``autorizar_envio_producao = "false"`` (com aspas, virando string) o
    guard ABRIRIA em produção — o oposto do que ele pediu. Aqui a string é
    interpretada pelo conteúdo e qualquer valor ambíguo derruba o start.
    """
    if valor is None:
        return padrao
    if isinstance(valor, bool):
        return valor
    texto = str(valor).strip().lower()
    if texto in ('true', '1', 'sim', 'yes'):
        return True
    if texto in ('false', '0', 'nao', 'no'):
        return False
    raise RuntimeError(
        f"Valor booleano invalido em '{chave}': {valor!r}. "
        "Use true ou false (sem aspas) no config.toml."
    )


@event.listens_for(Engine, "connect")
def _set_sqlite_pragma(dbapi_connection, connection_record):
    """Configura pragmas do SQLite em toda nova conexão.

    - WAL (Write-Ahead Logging): permite leitura concorrente com escrita,
      evitando o erro 'database is locked' (comum com Flask dev server +
      scheduler em threads paralelas).
    - busy_timeout: aguarda até 30s quando o banco estiver ocupado.
    - synchronous=NORMAL: seguro com WAL e mais rápido que FULL.
    - foreign_keys=ON: garante integridade referencial (SQLite desliga por padrão).
    """
    if isinstance(dbapi_connection, __import__('sqlite3').Connection):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


class Config:
    """Configuração principal da aplicação"""

    # Carregar arquivos de configuração
    config_data = _carregar_toml(CONFIG_PATH)
    secrets_data = _carregar_toml(SECRETS_PATH)

    # ----------------------------------------------------------
    # Flask
    # ----------------------------------------------------------
    SECRET_KEY = os.getenv(
        'SECRET_KEY',
        config_data.get('app', {}).get('secret_key', os.urandom(24).hex())
    )
    DEBUG = _booleano(
        config_data.get('app', {}).get('debug', False),
        False, 'app.debug'
    )

    # ----------------------------------------------------------
    # Database SQLite (local)
    # ----------------------------------------------------------
    db_config = config_data.get('database', {})
    # `DATABASE_URL` no ambiente vence o arquivo, como no kernel. Existe para o
    # teste de ponta a ponta poder usar um banco ISOLADO: sem isso, o e2e roda
    # contra o banco de desenvolvimento — que tem a configuração do SSO salva
    # pela tela — e a "configuração do teste" não vale nada (foi o que aconteceu
    # em 20/10/2026: o fluxo saiu para o SSO de produção).
    SQLALCHEMY_DATABASE_URI = os.getenv(
        'DATABASE_URL',
        f"sqlite:///{os.path.join(BASE_DIR, db_config.get('sqlite_path', 'data/gnre.db'))}",
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {
        # WAL + pragmas são aplicados pelo listener _set_sqlite_pragma acima.
        # check_same_thread=False permite uso seguro em múltiplas threads
        # (Flask dev server + APScheduler).
        'connect_args': {'check_same_thread': False},
        'pool_pre_ping': True,
    }

    # ----------------------------------------------------------
    # Oracle Winthor — credenciais sensíveis via .env > secrets.toml > config.toml
    # ----------------------------------------------------------
    oracle_config = config_data.get('oracle', {})
    db_secrets = secrets_data.get('database', {})

    ORACLE_HOST = os.getenv(
        'ORACLE_HOST',
        oracle_config.get('host') or db_secrets.get('host')
    )
    ORACLE_PORT = int(os.getenv(
        'ORACLE_PORT',
        oracle_config.get('port') or db_secrets.get('port', 1521)
    ))
    ORACLE_SERVICE = os.getenv(
        'ORACLE_SERVICE',
        oracle_config.get('service') or db_secrets.get('service_name')
    )
    ORACLE_USER = os.getenv(
        'ORACLE_USER',
        oracle_config.get('user') or db_secrets.get('user')
    )
    ORACLE_PASSWORD = os.getenv(
        'ORACLE_PASSWORD',
        oracle_config.get('password') or db_secrets.get('password')
    )

    # ----------------------------------------------------------
    # GNRE
    # ----------------------------------------------------------
    gnre_config = config_data.get('gnre', {})

    GNRE_AMBIENTE = os.getenv(
        'GNRE_AMBIENTE',
        gnre_config.get('ambiente', 'homologacao')
    )
    GNRE_CERTIFICADO_PATH = os.getenv(
        'CERTIFICADO_PATH',
        gnre_config.get('certificado_path')
    )
    GNRE_CERTIFICADO_SENHA = os.getenv(
        'CERTIFICADO_SENHA',
        secrets_data.get('gnre', {}).get('certificado_senha')
    )
    GNRE_CNPJ = os.getenv(
        'GNRE_CNPJ',
        gnre_config.get('cnpj_emitente')
    )
    GNRE_IE = os.getenv(
        'GNRE_IE',
        gnre_config.get('ie_emitente')
    )
    GNRE_RECEITA_PADRAO = str(gnre_config.get('receita_padrao', '100102'))
    GNRE_TIPO_DOC_ORIGEM = str(gnre_config.get('tipo_documento_origem', '01'))
    GNRE_DIAS_VENCIMENTO = int(gnre_config.get('dias_vencimento', 15))
    # UFs em que o PERÍODO DE REFERÊNCIA (<referencia>) da guia é o mês/ano do
    # VENCIMENTO, e não o mês/ano da data de emissão da nota.
    #
    # SEFAZ-SE (receita 100102): rejeita o lote com 700 "Referencia deve ser a
    # mesma do vencimento informado" (campo ``item_referencia``) quando
    # ``referencia.mes/ano`` != mês/ano do ``dataVencimento`` — verificado em
    # produção em 23/10/2026 (851 rejeições; nenhuma com os dois iguais).
    # As demais UFs do portal nacional aceitam a referência pelo mês de
    # apuração da nota (ex.: BA/CE/GO/PR/RJ/RS/SC).
    #
    # Lista vazia = todas as UFs usam a data de emissão da nota (comportamento
    # histórico). Ajustável em /configuracao/parametros (overlay
    # ``gnre_ufs_referencia_vencimento``).
    #
    # ATENÇÃO (04/11/2026): o default ['SE'] fica AQUI, no código, e não só no
    # config.toml. O deploy (`.github/workflows/deploy.yml`) roda robocopy com
    # `/XF "config.toml"`, ou seja, o config.toml do SERVIDOR é preservado e
    # nunca recebe chaves novas. Um parâmetro novo que exista apenas no
    # config.toml simplesmente não existe em produção — foi o que manteve a SE
    # em erro 700 mesmo depois do deploy da correção.
    GNRE_UFS_REFERENCIA_VENCIMENTO = [
        str(uf).strip().upper()
        for uf in (gnre_config.get('ufs_referencia_vencimento') or ['SE'])
        if str(uf).strip()
    ]
    GNRE_RECEITAS_POSSIVEIS = gnre_config.get(
        'receitas_possiveis',
        ['100102']
    )

    # Autorização de envio ao webservice GNRE
    # - Homologação: default True (destrava emissão de teste)
    # - Produção: default False (guard de segurança mantido)
    GNRE_AUTORIZAR_ENVIO_HOMOLOGACAO = _booleano(
        gnre_config.get('autorizar_envio_homologacao', True),
        True, 'gnre.autorizar_envio_homologacao'
    )
    GNRE_AUTORIZAR_ENVIO_PRODUCAO = _booleano(
        gnre_config.get('autorizar_envio_producao', False),
        False, 'gnre.autorizar_envio_producao'
    )

    # URLs do webservice (permitem sobrescrever sem alterar código)
    GNRE_HOMOLOGACAO_URL = gnre_config.get(
        'homologacao_url', 'https://www.testegnre.pe.gov.br/gnreWS/services'
    )
    GNRE_PRODUCAO_URL = gnre_config.get(
        'producao_url', 'https://www.gnre.pe.gov.br/gnreWS/services'
    )

    # Verificação SSL/TLS do webservice.
    # - HOMOLOGAÇÃO: default False — o portal de teste costuma ter certificado
    #   com hostname incompatível (CERTIFICATE_VERIFY_FAILED / Hostname mismatch).
    # - PRODUÇÃO: sempre True (nunca desabilitar verificação em produção).
    GNRE_VERIFICAR_SSL_HOMOLOGACAO = _booleano(
        gnre_config.get('verificar_ssl_homologacao', False),
        False, 'gnre.verificar_ssl_homologacao'
    )
    GNRE_VERIFICAR_SSL_PRODUCAO = _booleano(
        gnre_config.get('verificar_ssl_producao', True),
        True, 'gnre.verificar_ssl_producao'
    )

    # Reconsulta de guias com recibo (protocolo GNRE).
    # - automatica=false → reconsulta 100% MANUAL (botão na tela /notas).
    # - automatica=true  → job no scheduler consulta os protocolos periodicamente.
    #   O job só executa em modo AUTOMÁTICO (guard is_automatico) — em modo
    #   MANUAL a reconsulta continua 100% pelo botão.
    GNRE_RECONSULTA_AUTOMATICA = _booleano(
        gnre_config.get('reconsulta_automatica', False),
        False, 'gnre.reconsulta_automatica'
    )
    # Intervalo do job automático em SEGUNDOS.
    # - Novo parâmetro: reconsulta_intervalo_segundos (recomendado 30s — a
    #   SEFAZ-BA pede nova consulta em ~30s após falha de comunicação).
    # - Fallback retrocompatível: reconsulta_intervalo_minutos * 60.
    GNRE_RECONSULTA_INTERVALO_SEGUNDOS = int(
        gnre_config.get(
            'reconsulta_intervalo_segundos',
            int(gnre_config.get('reconsulta_intervalo_minutos', 30)) * 60
        )
    )
    # Teto de reconsultas automáticas por guia. Após o teto (modo automático),
    # a guia é CANCELADA e uma NOVA guia é gerada automaticamente (protocolo
    # anterior não aprovado por experiência empírica da BA).
    GNRE_RECONSULTA_MAX_TENTATIVAS = int(
        gnre_config.get('reconsulta_max_tentativas', 20)
    )
    # Tempo mínimo entre reconsultas da MESMA guia (segundos) — evita sobrecarga
    # ao portal quando há muitas guias pendentes. Default 30 (job a cada 30s).
    GNRE_RECONSULTA_INTERVALO_POR_GUIA_SEGUNDOS = int(
        gnre_config.get('reconsulta_intervalo_por_guia_segundos', 30)
    )
    # Teto de GUIAS por lote no envio agrupado (divisão automática por UF +
    # teto por lote). O usuário seleciona N notas e o sistema divide os lotes
    # sozinho (ex.: 12 notas → lote 10 + lote 2).
    GNRE_LOTE_MAX_GUIAS = int(
        gnre_config.get('lote_max_guias', 10)
    )

    # Certificados digitais por filial (preparo futuro para múltiplos CNPJ).
    # Formato: {"CNPJ_FILIAL": "caminho/para/certificado.pfx"}
    # Se vazio, usa o certificado padrão (CERTIFICADO_PATH do .env).
    GNRE_CERTIFICADOS_FILIAIS = gnre_config.get('certificados_filiais', {})

    # ----------------------------------------------------------
    # Scheduler
    # ----------------------------------------------------------
    scheduler_config = config_data.get('scheduler', {})
    TIMEZONE = scheduler_config.get('timezone', 'America/Sao_Paulo')
    # Intervalo (minutos) do job recorrente de integração automática.
    # Ajustável em /configuracao/parametros (overlay) com fallback aqui.
    # A reconsulta de protocolos GNRE usa regra própria ([gnre] reconsulta_*).
    INTEGRACAO_INTERVALO_MINUTOS = int(
        scheduler_config.get('integracao_intervalo_minutos', 5)
    )

    # ----------------------------------------------------------
    # Filiais
    # ----------------------------------------------------------
    # Lista vazia = TODAS as filiais do ERP (decisão do usuário em 23/11/2026).
    # A seleção da tela /configuracao/filiais tem prioridade sobre este valor.
    FILIAIS = config_data.get('filiais', {}).get('codigos', [])


    # ----------------------------------------------------------
    # Segurança da sessão (produção — HTTPS via IIS/ARR)
    # ----------------------------------------------------------
    # Cookies marcados como Secure/SameSite/HttpOnly. Em produção atrás do
    # proxy (IIS/ARR + ProxyFix) o Flask identifica HTTPS pelo cabeçalho
    # X-Forwarded-Proto.
    SESSION_COOKIE_NAME = 'wingnre_session'
    SESSION_COOKIE_HTTPONLY = True
    # A flag Secure do cookie é decidida POR REQUISIÇÃO no app/__init__.py
    # (before_request → session.cookie_secure = request.is_secure):
    #   - HTTPS (produção atrás do IIS/ARR): cookie Secure (exigido).
    #   - HTTP (desenvolvimento local/rede interna, ex.:
    #     http://192.168.0.10:5000): cookie SEM Secure — caso contrário o
    #     navegador descarta o cookie e o login entra em loop de redirect.
    # O valor estático abaixo é apenas o padrão; o ajuste dinâmico tem precedência.
    SESSION_COOKIE_SECURE = _booleano(
        config_data.get('app', {}).get('session_cookie_secure', False),
        False, 'app.session_cookie_secure'
    )
    SESSION_COOKIE_SAMESITE = config_data.get(
        'app', {}
    ).get('session_cookie_samesite', 'Lax')
    # Duração da sessão logada: 24 horas de INATIVIDADE, renovada a cada
    # requisição (SESSION_REFRESH_EACH_REQUEST=True). Pedido do usuário em
    # 10/11/2026 ("aumente o tempo de logout automático para 24h"): antes o
    # cookie comum era de sessão do navegador (morria ao fechar) e o "manter
    # conectado" valia 1 dia.
    #
    # Desde 10/11/2026 TODA sessão logada é permanente (auth_service.
    # login_usuario), então este é o único número que define o logout
    # automático — vale para o login próprio e para a entrada pelo SSO.
    PERMANENT_SESSION_LIFETIME = timedelta(hours=24)
    SESSION_REFRESH_EACH_REQUEST = True
    # Mantido com o mesmo valor: era a duração do "manter conectado" no login.
    # O checkbox continua na tela, mas hoje não muda mais a duração — as duas
    # trilhas usam 24h.
    REMEMBER_ME_SESSION_LIFETIME = timedelta(hours=24)

    # Em produção, forçar geração de URLs com https (url_for/redirect).
    # O ProxyFix (servidor.py) já converte via X-Forwarded-Proto; este
    # fallback garante https mesmo se o cabeçalho não chegar.
    PREFERRED_URL_SCHEME = 'https'

    # Flask-WTF / CSRF
    WTF_CSRF_CHECK_DEFAULT = True
    # O token CSRF fica válido por toda a sessão do navegador (sem expiração
    # curta), evitando atrito de formulários preenchidos por muito tempo.
    WTF_CSRF_TIME_LIMIT = None

    # ----------------------------------------------------------
    # Integração
    # ----------------------------------------------------------
    integracao_config = config_data.get('integracao', {})
    # UFs que NÃO usam o portal nacional GNRE (possuem integração própria).
    # Para essas UFs: importa a nota do Oracle e lança direto no PCLANC
    # (sem emissão de GNRE no portal nacional).
    UFS_SEM_GNRE = [uf.upper() for uf in integracao_config.get('ufs_sem_gnre', [])]

    # Janela (dias) para verificação de cancelamentos no Winthor
    # (PCNFSAID.DTCANCEL). Valor configurável em /configuracao/parametros
    # (overlay) — este é apenas o fallback do config.toml para o 1º deploy.
    CANCELAMENTOS_JANELA_DIAS = int(
        integracao_config.get('cancelamentos_janela_dias', 15)
    )

    # UFs cujo FCP (FECOEP) NÃO é emitido junto com a GNRE de DIFAL no portal
    # nacional — o FCP deve ser emitido DIRETAMENTE na página própria da UF.
    # Estrutura: { 'UF': { 'link': str, 'tipo_receita': str, 'codigo_receita': str } }
    # Para essas UFs a guia GNRE é emitida SOMENTE com o DIFAL (valor_fecp = 0)
    # e a tela /notas exibe um ícone (i) com o link/receita para emissão manual.
    FCP_SEPARADO_UF = {
        str(uf).strip().upper(): {
            'link': str(dados.get('link', '')).strip(),
            'tipo_receita': str(dados.get('tipo_receita', '')).strip(),
            'codigo_receita': str(dados.get('codigo_receita', '')).strip(),
        }
        for uf, dados in integracao_config.get('fcp_separado', {}).items()
        if isinstance(dados, dict)
    }

    # ----------------------------------------------------------
    # Fornecedores SEFAZ por UF (padrão do sistema — configuração não-sensível)
    # Estrutura: { UF: (codfornec, nome) }
    # CODCONTA e histórico padrão são únicos para todas as UFs.
    # ----------------------------------------------------------
    fornecedores_uf_config = config_data.get('fornecedores_uf', {})
    CODCONTA_PADRAO = fornecedores_uf_config.get('codconta_padrao', '100018')
    HISTORICO_PADRAO = fornecedores_uf_config.get(
        'historico_padrao', 'DIFAL - ICMS Diferencial de Aliquota'
    )
    FORNECEDORES_UF = {
        uf.upper(): (dados.get('codfornec'), dados.get('nome'))
        for uf, dados in fornecedores_uf_config.get('fornecedores', {}).items()
    }

    # ----------------------------------------------------------
    # CNPJ oficial da SEFAZ de cada UF (favorecido da GNRE de DIFAL)
    # ----------------------------------------------------------
    # Para corrigir outra UF: editar no cadastro da UF (tela) ou mudar aqui e
    # rodar ``scripts/vincular_cnpj_sefaz.py --aplicar-catalogo --forcar``.
    CNPJ_SEFAZ_UF = {
        'AL': '12200192000169',
        'AM': '04312377000137',
        'BA': '13937073000156',
        'CE': '07954597000152',
        'DF': '50876159000142',
        'ES': '27080571000130',
        'GO': '01409655000180',
        'MA': '07467623000118',
        'MG': '16907746000113',
        'MT': '03507415000578',
        'PA': '05054903000179',
        'PR': '76416890000189',
        'RJ': '42498675000152',
        'SC': '82951310000156',
        'SP': '46377222000129',
        'RN': '08241739000288',
        'RO': '05599253000147',
        'RR': '16723250000190',
        'RS': '87958674000181',
        'SE': '34841179000121',
        'TO': '25043514000155',
        'AC': '04034484000140',
        'MS': '02935843000105',
        'PB': '08761132000148',
        'PE': '10572014000133',
        'PI': '06553556000191',
    }
    # Overlay do config.toml: { UF = "cnpj" } (só dígitos; a carga normaliza).
    for _uf, _cnpj in (config_data.get('sefaz_cnpj_uf', {}) or {}).items():
        if isinstance(_uf, str) and _cnpj:
            CNPJ_SEFAZ_UF[_uf.strip().upper()] = ''.join(
                c for c in str(_cnpj) if c.isdigit()
            )
