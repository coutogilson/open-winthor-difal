"""Serviço de autenticação de usuários via tabela PCEMPR do Oracle."""
from functools import wraps
import oracledb

from flask import session, redirect, url_for, request, current_app

from app.services.query_registry import QUERY_AUTENTICAR_PCEMPR
from app.services.logger_setup import get_logger
from config.config import Config

logger = get_logger('auth', arquivo='app')


class AutenticacaoIndisponivelError(Exception):
    """Erro de sistema na autenticação (conexão/query Oracle).

    Diferente de credencial inválida: indica que o serviço está
    temporariamente indisponível (sem acesso ao banco), portanto NÃO
    deve contar como tentativa de senha errada nem bloquear o IP.
    """


class AuthService:
    """Autentica usuários do ERP contra a tabela PCEMPR do Winthor."""

    @staticmethod
    def _conectar():
        """Estabelece conexão Oracle para autenticação."""
        return oracledb.connect(
            user=Config.ORACLE_USER,
            password=Config.ORACLE_PASSWORD,
            dsn=oracledb.makedsn(
                host=Config.ORACLE_HOST,
                port=Config.ORACLE_PORT,
                service_name=Config.ORACLE_SERVICE
            )
        )

    @classmethod
    def autenticar_usuario(cls, usuariodb: str, senha: str) -> dict | None:
        """
        Valida usuário/senha no PCEMPR.

        A senha digitada é comparada apenas com o retorno de
        DECRYPT(SENHABD, USUARIOBD). NUNCA é armazenada em log.

        Returns:
            dict com dados do usuário (usuariodb, matricula, nome) se
            autenticado, ou None se a CREDENCIAL é inválida.

        Raises:
            AutenticacaoIndisponivelError: erro de sistema (conexão/query
            Oracle) — NÃO é senha errada e NÃO deve contar como tentativa
            de força bruta.
        """
        usuariodb = (usuariodb or '').strip().upper()
        if not usuariodb or not senha:
            return None

        connection = None
        try:
            connection = cls._conectar()
            cursor = connection.cursor()
            # Bind do usuário: o Oracle filtra UPPER(USUARIOBD) = UPPER(:usuariodb)
            # e retorna APENAS o registro correspondente (sem descarregar a tabela).
            cursor.execute(QUERY_AUTENTICAR_PCEMPR, {'usuariodb': usuariodb})
            colunas = [c[0] for c in cursor.description]
            registros = [dict(zip(colunas, row)) for row in cursor.fetchall()]
            cursor.close()

            if not registros:
                return None

            reg = registros[0]
            senha_dec = reg.get('SENHA_DEC')
            # Comparação case-insensitive: ignora maiúsculas/minúsculas na senha.
            # Ex.: SENHA = sENHA = senha
            if senha_dec is not None and str(senha_dec).upper() == senha.upper():
                return {
                    'usuariodb': reg.get('USUARIOBD'),
                    'matricula': reg.get('MATRICULA'),
                    'nome': reg.get('NOME'),
                }
            return None

        except oracledb.Error as e:
            logger.warning('Erro Oracle na autenticação: %s', e)
            raise AutenticacaoIndisponivelError(
                f'Erro de comunicação com o banco: {e}'
            ) from e
        except Exception as e:
            logger.warning('Erro na autenticação: %s', e)
            raise AutenticacaoIndisponivelError(
                f'Erro interno do serviço de autenticação: {e}'
            ) from e
        finally:
            if connection:
                connection.close()


# ---------------------------------------------------------------------------
# Helpers de sessão
# ---------------------------------------------------------------------------
def login_usuario(dados_usuario: dict, manter_conectado: bool = False) -> None:
    """Grava usuário autenticado na sessão.

    A sessão é SEMPRE permanente (10/11/2026): com
    ``SESSION_REFRESH_EACH_REQUEST=True`` o Flask renova a validade a cada
    requisição ativa usando ``PERMANENT_SESSION_LIFETIME`` (24 horas de
    inatividade), e o cookie sobrevive ao fechamento do navegador. Antes, sem
    "manter conectado", o cookie era de sessão do navegador — o usuário caía
    no login a cada navegador reaberto (e a entrada pelo SSO, que chama esta
    função sem o parâmetro, ficava ainda mais curta).

    ``manter_conectado`` continua aceito para não quebrar as rotas de login,
    mas hoje não altera a duração (as duas trilhas valem 24h).
    """
    session['usuario'] = dados_usuario
    # Garante que a validade já usada no SAVE desta requisição seja a de 24h
    # (não a de um app.permanent_session_lifetime antigo), mesmo no 1º request.
    current_app.permanent_session_lifetime = Config.PERMANENT_SESSION_LIFETIME
    session.permanent = True


def logout_usuario() -> None:
    """Encerra a sessão do usuário, removendo também o flag "manter conectado"."""
    session.pop('usuario', None)
    session.permanent = False


def usuario_atual() -> dict | None:
    """Retorna usuário logado ou None."""
    return session.get('usuario')


def esta_logado() -> bool:
    """Verifica se há usuário autenticado na sessão."""
    return 'usuario' in session


def login_required(view_func):
    """Decorator que exige login nas rotas protegidas."""
    @wraps(view_func)
    def wrapped(*args, **kwargs):
        if not esta_logado():
            return redirect(url_for('auth.login', next=request.path))
        return view_func(*args, **kwargs)
    return wrapped