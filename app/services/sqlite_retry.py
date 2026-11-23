"""Resiliência a concorrência no SQLite local (WAL).

CONTEXTO (14/09/2026)
=====================
O sistema roda com o servidor de desenvolvimento do Flask (uma thread por
requisição) somado ao ``BackgroundScheduler`` do APScheduler (threads de
job) e ainda a processos auxiliares. O SQLite aceita **um único escritor**
por vez. Quando dois fluxos escrevem ao mesmo tempo, quem "perde a vez"
recebe ``sqlite3.OperationalError: database is locked``.

Dois agravantes foram identificados empiricamente:

1. **Auto-upgrade de lock não respeita ``busy_timeout``.** Se uma conexão
   já leu (transação de leitura aberta) e depois tenta escrever, o SQLite
   devolve ``SQLITE_BUSY`` **imediatamente** — o ``busy_timeout=30000``
   configurado em ``config/config.py`` não é aguardado nesse caso. Basta uma
   sessão do SQLAlchemy com transação aberta (qualquer ``SELECT`` faz isso),
   com objetos sujos pendentes, para que o próximo commit estoure sem
   esperar os 30s.

2. **Lock de escrita mantido durante I/O no Oracle.** Métodos que consultam
   o Oracle (lento) entre duas escritas no SQLite mantêm a transação de
   escrita aberta por vários segundos — todas as outras threads do sistema
   ficam bloqueadas nesse intervalo e podem falhar.

ESTE MÓDULO
===========
Fornece o tratamento padronizado: retry com backoff para erros de
concorrência do SQLite. O retry é seguro porque a exceção ocorre ANTES do
commit — a transação foi desfeita pelo próprio SQLite/SQLAlchemy e nenhuma
escrita parcial permanece no banco.
"""
import time

try:  # pragma: no cover - o SQLAlchemy está sempre instalado no projeto
    from sqlalchemy.exc import OperationalError as _SAOperationalError
except Exception:  # pragma: no cover
    _SAOperationalError = ()

# Total aguardado: 0,25 + 0,5 + 0,75 + 1 + 1,5 + 2 + 3 + 5 = ~14s.
# O objetivo é sobreviver a um round-trip do Oracle (1-5s) que esteja
# segurando o lock de escrita local — sem travar a tela do usuário.
ESPERAS_PADRAO = (0.25, 0.5, 0.75, 1.0, 1.5, 2.0, 3.0, 5.0)

# Mensagens do SQLite que caracterizam disputa por lock (transitória).
_MENSAGENS_CONCORRENCIA = (
    'database is locked',
    'database table is locked',
    'database schema is locked',
)


def erro_de_concorrencia(excecao) -> bool:
    """True se a exceção for uma disputa transitória por lock do SQLite.

    ``SQLITE_BUSY`` (database is locked) é transitório. ``SQLITE_LOCKED``
    (database table is locked) também. Ambos se resolvem repetindo a
    operação depois que o escritor atual terminar.
    """
    texto = str(excecao).lower()
    return any(mensagem in texto for mensagem in _MENSAGENS_CONCORRENCIA)


def _msg_amigavel(operacao: str, tentativas: int, espera_total: float) -> str:
    return (
        f'Não foi possível {operacao}: o banco de dados local ficou bloqueado '
        f'por outro processamento (backup automático, integração automática ou '
        f'importação de notas) durante {tentativas} tentativas em '
        f'{espera_total:.1f}s. Nenhum dado foi perdido — aguarde alguns '
        f'segundos e repita a operação.'
    )


def tentar(funcao, operacao='executar a operação', esperas=ESPERAS_PADRAO):
    """Executa ``funcao`` repetindo enquanto o erro for disputa de lock.

    Args:
        funcao: callable sem argumentos (ex.: ``lambda: db.session.commit()``).
        operacao: descrição usada na mensagem de erro final.
        esperas: tupla de pausas em segundos entre as tentativas.

    Returns:
        O retorno de ``funcao``.

    Raises:
        RuntimeError: quando todas as tentativas falharem por bloqueio, com
            mensagem em português pronta para exibição ao usuário.
        Exception: qualquer outra exceção é propagada sem alteração.
    """
    espera_acumulada = 0.0
    tentativas = 0
    for pausa in esperas:
        tentativas += 1
        try:
            return funcao()
        except Exception as e:  # noqa: BLE001 - repassado quando não é lock
            if not erro_de_concorrencia(e):
                raise
            time.sleep(pausa)
            espera_acumulada += pausa

    # Última tentativa, sem pausa após (a mensagem de erro é a do SQLite
    # apenas se ela não for de concorrência).
    tentativas += 1
    try:
        return funcao()
    except Exception as e:  # noqa: BLE001
        if not erro_de_concorrencia(e):
            raise
        raise RuntimeError(
            _msg_amigavel(operacao, tentativas, espera_acumulada)
        ) from e


def commit_retry(sessao=None, operacao='salvar os dados'):
    """Executa ``db.session.commit()`` tolerando disputa de lock do SQLite.

    Quando todas as tentativas falharem, faz ``rollback()`` para deixar a
    sessão limpa (evita o efeito colateral "This Session's transaction has
    been rolled back due to a previous exception during flush") e levanta
    ``RuntimeError`` com mensagem legível.

    IMPORTANTE: a MESMA sessão é preservada (nada de ``session.remove()``).
    Assim, os objetos já carregados pelo chamador continuam utilizáveis após
    a falha — os ``except`` dos laços de integração dependem disso para
    registrar ``nota.numnota`` no resumo.
    """
    if sessao is None:
        from app import db
        sessao = db.session

    try:
        return tentar(lambda: sessao.commit(), operacao=operacao)
    except RuntimeError:
        try:
            sessao.rollback()
        except Exception:  # pragma: no cover - sessão já inválida
            pass
        raise


def flush_retry(sessao=None, operacao='gravar os dados'):
    """Como ``commit_retry`` (mesma tolerância), mas para ``flush()``.

    Útil para materializar escritas pendentes e ENCERRAR a transação de
    escrita antes de uma chamada de rede (Oracle), reduzindo a janela em
    que o banco local fica bloqueado para as outras threads.
    """
    if sessao is None:
        from app import db
        sessao = db.session
    return tentar(lambda: sessao.flush(), operacao=operacao)


def transacao(funcao, sessao=None, operacao='gravar os dados',
              esperas=ESPERAS_PADRAO):
    """Executa um BLOCO de escrita inteiro com retry (execute + commit).

    Por que não basta repetir o ``commit()``: no SQLite a primeira instrução
    de escrita dentro de uma transação já tenta obter o lock exclusivo. Se
    outra thread estiver escrevendo, o erro ``database is locked`` aparece
    no PRÓPRIO ``execute()`` (ex.: ``INSERT ...`` do espelho local) — antes
    de qualquer commit. Repetir apenas o commit nunca resolveria esse caso.

    Em cada tentativa: desfaz a transação anterior (``rollback``), reexecuta
    o bloco e confirma. É seguro porque um ``rollback`` restaura as
    alterações pendentes do ORM — nada parcial fica gravado.

    Uso real (espelho local de um lançamento PCLANC)::

        db.session.add(lancamento_local)
        transacao(
            lambda: db.session.flush(),
            operacao='registrar o lançamento no espelho local (SQLite)',
        )

    Raises:
        RuntimeError: esgotadas as tentativas por bloqueio (mensagem legível).
        Exception: qualquer erro que não seja de concorrência é propagado.
    """
    if sessao is None:
        from app import db
        sessao = db.session

    espera_acumulada = 0.0
    tentativas = 0
    for pausa in tuple(esperas) + (None,):
        tentativas += 1
        try:
            resultado = funcao()
            sessao.commit()
            return resultado
        except Exception as e:  # noqa: BLE001
            if not erro_de_concorrencia(e):
                raise
            try:
                sessao.rollback()
            except Exception:  # pragma: no cover - sessão já inválida
                pass
            if pausa is None:
                raise RuntimeError(
                    _msg_amigavel(operacao, tentativas, espera_acumulada)
                ) from e
            time.sleep(pausa)
            espera_acumulada += pausa
