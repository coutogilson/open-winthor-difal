"""Configuração centralizada de logging da aplicação.

Todos os logs são gravados em ``logs/`` com rotação diária:
- ``logs/app.log``      — logs gerais da aplicação
- ``logs/sync.log``     — logs de sincronização Winthor (queries SQL)
- ``logs/gnre.log``     — logs de integração GNRE (webservice)
- ``logs/erros.log``    — apenas erros e exceções

Uso:
    from app.services.logger_setup import get_logger, LOG_DIR

    logger = get_logger('winthor_sync')
    logger.info('Mensagem...')
"""
import atexit
import logging
import os
import sys
import time
from logging.handlers import TimedRotatingFileHandler

# Diretório de logs (raiz do projeto /logs)
BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
LOG_DIR = os.path.join(BASE_DIR, 'logs')
LOG_FORMATO = '%(asctime)s | %(levelname)-8s | %(name)s | %(message)s'
LOG_DATA = '%Y-%m-%d %H:%M:%S'

# Registrar onde os logs estão sendo armazenados para uso
# no painel / integração.
LOG_CAMINHOS = {
    'app': os.path.join(LOG_DIR, 'app.log'),
    'sync': os.path.join(LOG_DIR, 'sync.log'),
    'gnre': os.path.join(LOG_DIR, 'gnre.log'),
    'erros': os.path.join(LOG_DIR, 'erros.log'),
}

# Cache de handlers por arquivo — garante que cada arquivo de log tenha
# UM ÚNICO handler, independente de quantos loggers o utilizem.
# Evita múltiplos file descriptors para o mesmo arquivo (lock no Windows
# ao rotacionar) e reduz a abertura desnecessária de arquivos.
_HANDLERS_POR_ARQUIVO: dict = {}


def _garantir_diretorio():
    """Cria o diretório de logs se não existir."""
    if not os.path.exists(LOG_DIR):
        os.makedirs(LOG_DIR, exist_ok=True)


class SafeTimedRotatingFileHandler(TimedRotatingFileHandler):
    """TimedRotatingFileHandler resiliente para Windows.

    No Windows, ``os.rename`` falha com ``PermissionError (WinError 32)``
    quando o arquivo está aberto por outro processo — por exemplo, quando
    o reloader do Flask (debug=True) reinicia a aplicação e o processo
    antigo ainda mantém o arquivo de log aberto durante o shutdown.

    Este handler:
    - Tenta a rotação com retries (backoff curto);
    - Se ainda falhar, NÃO derruba a aplicação: reabre o arquivo atual e
      adia a rotação para a próxima tentativa;
    - ``handleError`` é sobrescrito: o comportamento padrão imprime o
      traceback no stderr, o que pode causar crash no shutdown do
      interpretador com threads daemon ativas (Fatal Python error:
      _enter_buffered_busy). Aqui apenas um aviso curto é impresso.
    """

    _RETRIES = 3
    _BACKOFF_BASE = 0.5  # segundos
    _ADIAR_ROTACAO_SEG = 300  # 5 minutos

    def doRollover(self):
        """Executa a rotação com tolerância a falhas (Windows)."""
        ultimo_erro = None

        if self.stream:
            self.stream.close()
            self.stream = None

        for tentativa in range(1, self._RETRIES + 1):
            try:
                super().doRollover()
                return
            except OSError as e:
                ultimo_erro = e
                if tentativa < self._RETRIES:
                    time.sleep(self._BACKOFF_BASE * tentativa)

        # Falhou após todos os retries — reabre o arquivo atual e adia a
        # próxima tentativa para não tentar a cada escrita.
        if not self.stream:
            try:
                self._open()
            except OSError:
                pass

        if ultimo_erro is not None:
            print(
                f"[logger_setup] Aviso: falha ao rotacionar '{self.baseFilename}' "
                f"({ultimo_erro}). Nova tentativa em {self._ADIAR_ROTACAO_SEG // 60} min.",
                flush=True,
            )
            agora = int(time.time())
            if self.rolloverAt <= agora:
                self.rolloverAt = agora + self._ADIAR_ROTACAO_SEG

    def handleError(self, record):
        """Substitui o comportamento padrão do logging (evita stderr).

        O padrão imprime '--- Logging error ---' + traceback no stderr,
        o que pode causar 'Fatal Python error: _enter_buffered_busy' no
        shutdown do interpretador quando há threads daemon ativas.
        """
        try:
            print(
                f"[logger_setup] Aviso: erro ao gravar log em '{self.baseFilename}'.",
                flush=True,
            )
        except Exception:
            pass


def _criar_handler(nome_arquivo: str, nivel: int = logging.INFO) -> SafeTimedRotatingFileHandler:
    """Cria (ou reutiliza) o handler do arquivo de log com rotação diária.

    Um único handler é compartilhado por todos os loggers que gravam no
    MESMO arquivo (cache em ``_HANDLERS_POR_ARQUIVO``). Isso evita lock de
    arquivo no Windows (múltiplos file descriptors para o mesmo path).

    Args:
        nome_arquivo: caminho completo do arquivo de log.
        nivel: nível mínimo a gravar no arquivo.

    Returns:
        SafeTimedRotatingFileHandler configurado.
    """
    _garantir_diretorio()

    # Normaliza o caminho para o cache (independe de separadores/symlinks).
    chave = os.path.normcase(os.path.abspath(nome_arquivo))

    handler = _HANDLERS_POR_ARQUIVO.get(chave)
    if handler is not None:
        # O handler compartilhado usa o menor nível solicitado (o logger
        # mais permissivo define o nível do arquivo — não perdemos logs).
        if nivel < handler.level:
            handler.setLevel(nivel)
        return handler

    handler = SafeTimedRotatingFileHandler(
        nome_arquivo,
        when='midnight',
        interval=1,
        backupCount=30,        # mantém 30 dias de histórico
        encoding='utf-8'
    )
    handler.setLevel(nivel)
    handler.setFormatter(logging.Formatter(LOG_FORMATO, LOG_DATA))
    _HANDLERS_POR_ARQUIVO[chave] = handler
    return handler


def get_logger(nome: str, arquivo: str = 'app', nivel_arquivo: int = logging.DEBUG):
    """Retorna um logger configurado para gravar em ``logs/<arquivo>.log``.

    O arquivo de log grava em nível DEBUG (inclui o SQL executado);
    o console grava apenas INFO.

    Args:
        nome: Nome do logger (ex: 'winthor_sync', 'gnre_service').
        arquivo: Chave em LOG_CAMINHOS ('app', 'sync', 'gnre', 'erros').
        nivel_arquivo: Nível mínimo a gravar no arquivo (default DEBUG;
            usa WARNING quando arquivo='erros').

    Returns:
        logging.Logger configurado (com handler de arquivo).
    """
    logger = logging.getLogger(nome)

    # Evitar duplicação de handlers se o logger já foi configurado
    if not logger.handlers:
        logger.setLevel(logging.DEBUG)

        if arquivo == 'erros':
            nivel_arquivo = logging.WARNING

        caminho_arquivo = LOG_CAMINHOS.get(arquivo, LOG_CAMINHOS['app'])

        # Handler principal (arquivo) — grava inclusive o SQL (DEBUG)
        logger.addHandler(_criar_handler(caminho_arquivo, nivel_arquivo))

        # Handler console (para desenvolvimento/scripts) — apenas INFO.
        # Usa sys.stdout (não stderr): evita escrita no stderr durante o
        # shutdown de threads daemon (risco de _enter_buffered_busy).
        console = logging.StreamHandler(sys.stdout)
        console.setLevel(logging.INFO)
        console.setFormatter(logging.Formatter('%(message)s'))
        logger.addHandler(console)

        # Correção: os logs de erro também vão para logs/erros.log
        if arquivo != 'erros':
            logger.addHandler(_criar_handler(LOG_CAMINHOS['erros'], logging.ERROR))

    return logger


@atexit.register
def _fechar_handlers():
    """Fecha os handlers compartilhados no shutdown (libera arquivos).

    Ajuda o reloader do Flask (debug=True): quando o processo antigo
    finaliza, os arquivos de log são liberados para o processo novo.
    """
    for handler in _HANDLERS_POR_ARQUIVO.values():
        try:
            handler.close()
        except Exception:
            pass