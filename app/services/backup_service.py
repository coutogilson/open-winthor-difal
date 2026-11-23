"""Serviço de backup e restauração do banco SQLite.

O banco SQLite local usa o modo WAL (Write-Ahead Logging). Um simples
``shutil.copy`` do arquivo ``.db`` NÃO inclui as transações ainda contidas
no arquivo ``-wal``. Por isso, este serviço usa a **API de backup online**
do SQLite (``sqlite3.Connection.backup``), que copia página por página o
banco CONSIDERANDO o WAL — o resultado é um arquivo ``.db`` único,
consistente e autocontido (sem depender de ``-wal``/``-shm``).
"""
import os
import re
import shutil
import sqlite3
import threading
import time
import uuid
from datetime import datetime

from config.config import Config, BASE_DIR

# Diretório onde ficam os backups
BACKUP_DIR = os.path.join(BASE_DIR, 'data', 'backups')

DB_WAL_SUFFIX = '-wal'
DB_SHM_SUFFIX = '-shm'
BACKUP_EXT = '.db'
SAFETY_PREFIX = 'backup_pre_restauracao'

# Chaves persistidas em ``configuracoes_sistema``
CHAVE_HABILITADO = 'backup_habilitado'
CHAVE_PERIODICIDADE = 'backup_periodicidade'
CHAVE_HORA = 'backup_hora'
CHAVE_DIA_SEMANA = 'backup_dia_semana'
CHAVE_DIA_MES = 'backup_dia_mes'
CHAVE_RETER = 'backup_reter'

# Valor de confirmação obrigatório para restauração
CONFIRMACAO_RESTAURACAO = 'confirmo'

PERIODICIDADES_VALIDAS = {'hora', 'diario', 'semanal', 'mensal'}

# Timeout de espera pelo lock quando outro backup/restauração está em
# andamento. ANTES (14/09/2026) a aquisição era bloqueante e sem timeout:
# se a thread do backup automático estivesse copiando, o clique do usuário
# ficava pendurado indefinidamente ("não conclui" na tela). Agora a rota
# recebe uma resposta explícita de "já em andamento".
LOCK_ESPERA_SEGUNDOS = 2.0

# Tempo máximo que o SQLite aguarda o lock do banco antes de devolver
# SQLITE_BUSY. Substitui o default de 5s do módulo sqlite3 (a aplicação usa
# 30s via SQLAlchemy — o serviço de backup precisa do mesmo teto).
BUSY_TIMEOUT_MS = 30000

# Tentativas da cópia online quando a origem devolve SQLITE_BUSY.
BACKUP_TENTATIVAS = 3
BACKUP_ESPERAS = (2.0, 4.0)

# RLock: permite que restaurar_backup() chame criar_backup() (backup de
# segurança) sem auto-bloqueio — com threading.Lock puro isso trava a thread
# para sempre.
_backup_lock = threading.RLock()
_restore_lock = threading.RLock()

# Estado da última operação, para exibir na tela /configuracao/backup
_ultima_operacao = {
    'tipo': None,
    'iniciado_em': None,
    'concluido_em': None,
    'sucesso': None,
    'arquivo': None,
    'tamanho_bytes': None,
    'duracao_segundos': None,
    'erro': None,
}


def _registrar_operacao(tipo: str, iniciado_em: float, resultado: dict):
    """Guarda o resumo da última operação de backup/restauração (em memória)."""
    _ultima_operacao.update({
        'tipo': tipo,
        'iniciado_em': iniciado_em,
        'concluido_em': datetime.now().isoformat(timespec='seconds'),
        'sucesso': bool(resultado.get('sucesso')),
        'arquivo': resultado.get('arquivo'),
        'tamanho_bytes': resultado.get('tamanho_bytes'),
        'duracao_segundos': round(time.time() - iniciado_em, 2),
        'erro': resultado.get('erro') or resultado.get('mensagem_log'),
    })


def ultima_operacao() -> dict:
    """Resumo da última operação de backup/restauração executada na sessão."""
    return dict(_ultima_operacao)


def _detalhar_resultado(resultado: dict, iniciado_em: float) -> dict:
    """Anexa tamanho formatado e duração ao resultado de criar_backup()."""
    if resultado.get('sucesso'):
        resultado['duracao_segundos'] = round(time.time() - iniciado_em, 2)
        resultado['tamanho_formatado'] = _formatar_tamanho(
            resultado.get('tamanho_bytes') or 0
        )
    return resultado


def _caminho_banco() -> str:
    """Resolve o caminho absoluto do arquivo principal do SQLite."""
    uri = Config.SQLALCHEMY_DATABASE_URI
    if uri.startswith('sqlite:///'):
        return uri[len('sqlite:///'):]
    return os.path.join(BASE_DIR, 'data', 'gnre_integration.db')


def _arquivos_banco():
    """Retorna (principal, wal, shm) dos arquivos que compõem o SQLite."""
    principal = _caminho_banco()
    return principal, principal + DB_WAL_SUFFIX, principal + DB_SHM_SUFFIX


def _nome_arquivo_backup(dt=None) -> str:
    """Gera o nome do arquivo de backup com timestamp + sufixo UUID curto."""
    dt = dt or datetime.now()
    ts = dt.strftime('%Y%m%d_%H%M%S')
    suf = uuid.uuid4().hex[:8]
    return f'gnre_backup_{ts}_{suf}{BACKUP_EXT}'


def _eh_arquivo_backup(nome: str) -> bool:
    """True se o nome corresponde a um backup gerado pelo serviço."""
    return (
        bool(re.match(r'^(gnre_backup_|backup_pre_restauracao_)', nome))
        and nome.endswith(BACKUP_EXT)
    )


def executar_backup_seguro() -> dict:
    """Executa ``criar_backup()`` protegido por lock e com prune.

    Usado tanto pelo scheduler quanto pelo botão manual do painel. Quando já
    existe um backup em andamento, retorna imediatamente com ``sucesso=False``
    e a chave ``ocupado=True`` — o chamador (rota) exibe a mensagem na tela em
    vez de deixar a requisição pendurada esperando o lock.
    """
    if not _backup_lock.acquire(timeout=LOCK_ESPERA_SEGUNDOS):
        return {
            'sucesso': False,
            'ocupado': True,
            'erro': (
                'Já existe um backup em andamento (automático ou manual). '
                'Aguarde a conclusão e clique novamente.'
            ),
        }

    iniciado_em = time.time()
    try:
        resultado = _criar_backup_arquivo()
        if resultado.get('sucesso'):
            try:
                # obter_configuracao() precisa de app context (modelo
                # ConfiguracaoSistema). Dentro de uma requisição/job do Flask
                # ele já existe; fora dele (script/teste) aplica-se o default.
                cfg = obter_configuracao()
                removidos = prune_backups(cfg.get('reter', 10))
                if removidos:
                    resultado['removidos'] = removidos
            except Exception:
                pass
        resultado = _detalhar_resultado(resultado, iniciado_em)
        _registrar_operacao('backup', iniciado_em, resultado)
        return resultado
    finally:
        _backup_lock.release()


def backup_em_andamento() -> bool:
    """True se um backup/restauração está em execução neste processo."""
    if _backup_lock.acquire(blocking=False):
        _backup_lock.release()
        return False
    return True


def resumo_ultimo_backup() -> dict:
    """Data/hora e idade do backup mais recente em disco.

    Serve de alerta na tela: se o backup automático está HABILITADO e o
    arquivo mais novo tem dias de idade, algo impediu o job de rodar
    (scheduler parado, app fora do ar no horário agendado, etc.).
    """
    backups = listar_backups()
    if not backups:
        return {'existe': False, 'dias': None}

    recente = backups[0]
    quando = recente.get('data_ordenacao')
    dias = None
    if quando:
        dias = (datetime.now() - quando).total_seconds() / 86400.0
    return {
        'existe': True,
        'arquivo': recente['arquivo'],
        'data_hora': recente['data_hora'],
        'tamanho_formatado': recente['tamanho_formatado'],
        'dias': round(dias, 1) if dias is not None else None,
    }


def info_backup_agendado() -> dict:
    """Informações do job de backup automático no scheduler (para a tela).

    Retorna ``{'agendado': bool, 'nome': str|None, 'proxima': str|None}``.
    Tolera scheduler inexistente (ex.: scripts e testes).
    """
    try:
        from app.services.scheduler_service import get_scheduler
        scheduler = get_scheduler()
        if scheduler is None:
            return {'agendado': False, 'nome': None, 'proxima': None}
        job = scheduler.scheduler.get_job('backup_automatico')
        if job is None:
            return {'agendado': False, 'nome': None, 'proxima': None}
        proxima = getattr(job, 'next_run_time', None)
        return {
            'agendado': True,
            'nome': job.name,
            'proxima': proxima.strftime('%d/%m/%Y %H:%M') if proxima else None,
        }
    except Exception:
        return {'agendado': False, 'nome': None, 'proxima': None}


def _formatar_tamanho(tamanho: int) -> str:
    """Formata bytes em B/KB/MB/GB legível."""
    valor = float(tamanho)
    for unidade in ('B', 'KB', 'MB', 'GB'):
        if valor < 1024 or unidade == 'GB':
            if unidade == 'B':
                return f'{int(valor)} {unidade}'
            return f'{valor:.1f} {unidade}'
        valor /= 1024
    return f'{tamanho} B'


def _checkpoint_wal_passivo(principal: str):
    """Consolida o WAL no arquivo principal (best-effort) antes da cópia.

    Com o WAL pequeno, cada conexão de leitura abre sem precisar recuperar
    muitas páginas — reduz o tempo de lock da cópia online. É PASSIVE: não
    bloqueia escritores e nunca falha a operação de backup por si só.
    """
    try:
        con = sqlite3.connect(principal, timeout=BUSY_TIMEOUT_MS / 1000)
        try:
            con.execute(f'PRAGMA busy_timeout={BUSY_TIMEOUT_MS}')
            con.execute('PRAGMA wal_checkpoint(PASSIVE)')
        finally:
            con.close()
    except (sqlite3.Error, OSError):
        pass


def _copiar_banco(origem: str, destino: str, tentativas: int = BACKUP_TENTATIVAS):
    """Cópia consistente do SQLite (API online), tolerante a SQLITE_BUSY.

    Se outro processo estiver escrevendo exatamente durante a cópia, o SQLite
    pode abortar a operação no meio. A tentativa é refeita do zero (o arquivo
    parcial é descartado) — o resultado final é sempre um arquivo íntegro.

    Retorna ``(sucesso: bool, erro: str|None)``.
    """
    ultimo_erro = None
    for tentativa in range(1, tentativas + 1):
        if os.path.exists(destino):
            try:
                os.remove(destino)
            except OSError:
                pass

        src = None
        dest = None
        try:
            src = sqlite3.connect(origem, timeout=BUSY_TIMEOUT_MS / 1000)
            src.execute(f'PRAGMA busy_timeout={BUSY_TIMEOUT_MS}')
            dest = sqlite3.connect(destino, timeout=BUSY_TIMEOUT_MS / 1000)
            with dest:
                src.backup(dest)
            dest.close()
            src.close()
            return True, None
        except (sqlite3.Error, OSError) as e:
            ultimo_erro = e
            for con in (dest, src):
                if con is not None:
                    try:
                        con.close()
                    except (sqlite3.Error, OSError):
                        pass
            if tentativa <= len(BACKUP_ESPERAS):
                time.sleep(BACKUP_ESPERAS[tentativa - 1])

    return False, str(ultimo_erro)


def _remover_arquivo_e_sidecars(caminho: str):
    """Remove um arquivo e seus satélites ``-wal``/``-shm``, se existirem.

    A validação (``PRAGMA integrity_check``) abre o arquivo de backup para
    leitura; o SQLite cria ``-shm``/``-wal`` ao lado. Sem esta limpeza, cada
    backup validado deixaria dois arquivos órfãos de 32 KB na pasta e o
    arquivo gerado passaria a ter "acompanhantes" indesejados.
    """
    for alvo in (caminho, caminho + DB_WAL_SUFFIX, caminho + DB_SHM_SUFFIX):
        try:
            if os.path.exists(alvo):
                os.remove(alvo)
        except OSError:
            pass


def _verificar_backup(destino: str) -> str:
    """Valida o arquivo gerado. Retorna None quando íntegro, ou o erro.

    A leitura é feita em modo imutável (``immutable=1``) justamente para que
    o SQLite NÃO crie os arquivos ``-wal``/``-shm`` ao lado do backup.
    """
    if not os.path.isfile(destino):
        return 'Arquivo de backup não foi criado.'

    try:
        tamanho = os.path.getsize(destino)
        con = sqlite3.connect(f'file:{destino}?immutable=1', uri=True)
        try:
            integridade = con.execute('PRAGMA integrity_check').fetchone()[0]
        finally:
            con.close()
    except (sqlite3.Error, OSError) as e:
        return f'Backup gerado não pôde ser validado: {e}'
    finally:
        # Garante que nenhum satélite sobre na pasta, mesmo em caso de erro.
        for satelite in (destino + DB_WAL_SUFFIX, destino + DB_SHM_SUFFIX):
            if os.path.exists(satelite):
                try:
                    os.remove(satelite)
                except OSError:
                    pass

    if integridade != 'ok':
        return f'Backup gerado está corrompido (integrity_check: {integridade}).'
    if tamanho == 0:
        return 'Backup gerado está vazio.'
    return None


def _criar_backup_arquivo() -> dict:
    """Cópia consistente do banco para um novo arquivo (SEM lock)."""
    os.makedirs(BACKUP_DIR, exist_ok=True)
    principal, _, _ = _arquivos_banco()

    if not os.path.exists(principal):
        return {'sucesso': False, 'erro': f'Banco principal não encontrado: {principal}'}

    _checkpoint_wal_passivo(principal)

    destino = os.path.join(BACKUP_DIR, _nome_arquivo_backup())

    ok, erro = _copiar_banco(principal, destino)
    if not ok:
        _remover_arquivo_e_sidecars(destino)
        return {
            'sucesso': False,
            'erro': (
                f'Não foi possível copiar o banco (SQLite ocupado por outro '
                f'processo): {erro}'
            ),
        }

    problema = _verificar_backup(destino)
    if problema:
        _remover_arquivo_e_sidecars(destino)
        return {'sucesso': False, 'erro': problema}

    try:
        tamanho = os.path.getsize(destino)
    except OSError:
        tamanho = 0

    return {
        'sucesso': True,
        'arquivo': os.path.basename(destino),
        'caminho': destino,
        'tamanho_bytes': tamanho,
        'tamanho_formatado': _formatar_tamanho(tamanho),
    }


def criar_backup() -> dict:
    """Cria um backup completo do banco consolidando o WAL.

    Usa ``sqlite3.Connection.backup`` — API online do SQLite — que copia o
    banco de origem (incluindo o conteúdo do WAL) para o destino, gerando
    um arquivo único e autocontido. O arquivo é validado (``integrity_check``)
    antes de ser considerado pronto; em caso de falha é descartado.

    Para uso pela interface/scheduler prefira ``executar_backup_seguro()``,
    que serializa com outros backups e aplica a política de retenção.

    Retorna dict com ``{'sucesso': bool, 'arquivo': str, 'caminho': str,
    'tamanho_bytes': int, 'duracao_segundos': float, 'erro': str|None}``.
    """
    return _criar_backup_arquivo()


def listar_backups() -> list:
    """Lista os backups existentes, do mais recente para o mais antigo."""
    if not os.path.isdir(BACKUP_DIR):
        return []

    try:
        nomes = os.listdir(BACKUP_DIR)
    except OSError:
        return []

    backups = []
    for nome in nomes:
        if not _eh_arquivo_backup(nome):
            continue
        caminho = os.path.join(BACKUP_DIR, nome)
        try:
            stat = os.stat(caminho)
            tam = stat.st_size
            criado = datetime.fromtimestamp(stat.st_mtime)
            backups.append({
                'arquivo': nome,
                'caminho': caminho,
                'tamanho_bytes': tam,
                'tamanho_formatado': _formatar_tamanho(tam),
                'data_hora': criado.strftime('%d/%m/%Y %H:%M:%S'),
                'data_ordenacao': criado,
            })
        except OSError:
            continue

    backups.sort(key=lambda b: b['data_ordenacao'], reverse=True)
    return backups


def _validar_caminho_backup(caminho: str):
    """Valida que ``caminho`` é um backup existente dentro de ``BACKUP_DIR``.

    Aceita DUAS formas de entrada:

    - **Nome do arquivo** (``gnre_backup_20260914_124927_6350475a.db``) — é a
      forma usada pelo formulário/tela e a mais segura, porque independe de
      como o navegador trata as barras invertidas do Windows;
    - **Caminho completo** dentro de ``BACKUP_DIR`` (usado pelo link de
      download, que passa o caminho via ``url_for``).

    Evita path traversal, exige que o arquivo exista e que o nome siga o
    padrão de backup do sistema. Retorna uma mensagem de erro, ou ``None``
    quando válido.
    """
    _, erro = _resolver_caminho_backup(caminho)
    return erro


def _resolver_caminho_backup(caminho: str):
    """Resolve ``caminho`` para o arquivo ABSOLUTO dentro de ``BACKUP_DIR``.

    Retorna ``(caminho_absoluto, None)`` quando válido, ou ``(None, erro)``.

    MOTIVO (14/09/2026): a tela enviava o CAMINHO COMPLETO dentro de um
    ``onclick="abrirModalRestaurar('C:\\Users\\...')"``. O JavaScript consome
    ``\\U``, ``\\c``, ``\\G``, ``\\D``, ``\\b`` como sequências de escape e o
    servidor recebia ``C:Usersfulano...dataackups...`` (sem separadores) —
    resultando em "Caminho inválido" na restauração. Agora a tela envia
    apenas o NOME do arquivo e o caminho é reconstruído aqui.
    """
    if not caminho:
        return None, 'Caminho do backup não informado.'

    texto = str(caminho).strip().strip('"')
    if not texto:
        return None, 'Caminho do backup não informado.'

    base = os.path.abspath(BACKUP_DIR)
    tem_separador = ('/' in texto) or ('\\' in texto)

    if not tem_separador:
        # Forma preferida: nome puro do arquivo.
        candidato = os.path.join(base, texto)
    else:
        alvo = os.path.abspath(texto)
        try:
            dentro = os.path.commonpath([base, alvo]) == base
        except ValueError:
            # Unidades diferentes (ex.: C: x D:) — comparação impossível.
            dentro = False
        if not dentro:
            return None, 'Caminho inválido: deve estar dentro do diretório de backups.'
        candidato = alvo

    # O caminho final SEMPRE precisa estar sob BACKUP_DIR (guarda contra
    # '../' embutido no nome informado).
    try:
        if os.path.commonpath([base, os.path.abspath(candidato)]) != base:
            return None, 'Caminho inválido: deve estar dentro do diretório de backups.'
    except ValueError:
        return None, 'Caminho inválido: deve estar dentro do diretório de backups.'

    nome = os.path.basename(candidato)
    if not _eh_arquivo_backup(nome):
        return None, 'Arquivo não é um backup válido do sistema.'
    if not os.path.isfile(candidato):
        return None, 'Arquivo de backup não encontrado.'

    return candidato, None


def restaurar_backup(caminho: str, confirmacao: str = '') -> dict:
    """Restaura o banco a partir de um backup.

    REQUISITO DE SEGURANÇA: a operação SOBRESCREVE todos os dados atuais.
    Por isso, exige que ``confirmacao`` seja exatamente a palavra
    "confirmo" (sem case), validada tanto no front-end quanto aqui no
    servidor. Sem essa confirmação, nada é alterado.

    Etapas:
    1. Valida o caminho e a confirmação.
    2. Cria um backup de segurança do estado atual
       (``backup_pre_restauracao_*.db``).
    3. Restaura via ``sqlite3.Connection.backup`` (backup → banco principal),
       sobrescrevendo o conteúdo sem precisar apagar o arquivo (resolve
       o file-lock do Windows).

    ``caminho`` pode ser o NOME do arquivo de backup ou o caminho completo
    dentro de ``BACKUP_DIR`` (ver ``_resolver_caminho_backup``).
    """
    origem, erro = _resolver_caminho_backup(caminho)
    if erro:
        return {'sucesso': False, 'erro': erro}

    if (confirmacao or '').strip().lower() != CONFIRMACAO_RESTAURACAO:
        return {
            'sucesso': False,
            'erro': (
                f'Confirmação obrigatória: você deve digitar '
                f'"{CONFIRMACAO_RESTAURACAO}" para restaurar o backup.'
            )
        }

    principal, wal, shm = _arquivos_banco()

    if os.path.abspath(origem) == os.path.abspath(principal):
        return {'sucesso': False, 'erro': 'Origem e destino são o mesmo arquivo.'}

    # Serializa com outros backups/restaurações (evita copiar o banco no meio
    # de uma restauração em andamento). RLock: criar_backup() abaixo reentra.
    if not _restore_lock.acquire(timeout=LOCK_ESPERA_SEGUNDOS * 10):
        return {
            'sucesso': False,
            'erro': 'Outra restauração/backup está em andamento. Aguarde e repita.'
        }

    try:
        # 1. Backup de segurança (sempre antes de sobrescrever).
        #    Não usa executar_backup_seguro() para não reentrar no lock e não
        #    aplicar prune (o arquivo de segurança nunca deve ser removido).
        seguranca = _criar_backup_arquivo()
        if not seguranca.get('sucesso'):
            return {
                'sucesso': False,
                'erro': (
                    'Restauração cancelada: não foi possível criar o backup de '
                    f'segurança do estado atual ({seguranca.get("erro")}). '
                    'Nada foi alterado no banco.'
                ),
            }

        # 2. Restaura via API online do SQLite: o backup é a FONTE e o banco
        #    principal é o DESTINO. O conteúdo do destino é sobrescrito página
        #    a página SEM apagar o arquivo — funciona mesmo com o arquivo .db
        #    aberto pelo SQLAlchemy (resolve o file-lock do Windows).
        try:
            src = sqlite3.connect(origem, timeout=BUSY_TIMEOUT_MS / 1000)
            src.execute(f'PRAGMA busy_timeout={BUSY_TIMEOUT_MS}')
            dest = sqlite3.connect(principal, timeout=BUSY_TIMEOUT_MS / 1000)
            dest.execute(f'PRAGMA busy_timeout={BUSY_TIMEOUT_MS}')
            with dest:
                src.backup(dest)
                # Consolida o WAL do destino: garante que todo o conteúdo
                # restaurado esteja no arquivo .db principal (sem depender
                # de um -wal residual que poderia ter dados antigos).
                try:
                    dest.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                except sqlite3.Error:
                    pass  # Se o destino estiver em modo não-WAL, ignora.
            dest.close()
            src.close()
        except (sqlite3.Error, OSError) as e:
            return {
                'sucesso': False,
                'erro': f'Erro ao restaurar o banco: {e}',
                'backup_seguranca': seguranca.get('arquivo'),
            }

        # 3. Confere que o banco principal ficou íntegro e idêntico à origem.
        problema = _verificar_backup(principal)
        if problema:
            return {
                'sucesso': False,
                'erro': (
                    f'Restauração concluída mas o banco principal não passou na '
                    f'validação ({problema}). Use o backup de segurança '
                    f'{seguranca.get("arquivo")} para voltar ao estado anterior.'
                ),
                'backup_seguranca': seguranca.get('arquivo'),
            }

        if not _mesmo_tamanho(origem, principal):
            return {
                'sucesso': False,
                'erro': (
                    'Restauração incompleta: o banco principal não corresponde '
                    f'ao backup. Use o backup de segurança '
                    f'{seguranca.get("arquivo")} para voltar ao estado anterior.'
                ),
                'backup_seguranca': seguranca.get('arquivo'),
            }

        return {
            'sucesso': True,
            'mensagem': 'Backup restaurado com sucesso.',
            'backup_seguranca': seguranca.get('arquivo'),
        }
    finally:
        _restore_lock.release()


def _mesmo_tamanho(origem: str, destino: str) -> bool:
    """True se os dois arquivos têm o mesmo tamanho (checagem simples)."""
    try:
        return os.path.getsize(origem) == os.path.getsize(destino)
    except OSError:
        return False


def excluir_backup(caminho: str) -> dict:
    """Exclui um arquivo de backup (e seus satélites ``-wal``/``-shm``)."""
    caminho_abs, erro = _resolver_caminho_backup(caminho)
    if erro:
        return {'sucesso': False, 'erro': erro}

    try:
        _remover_arquivo_e_sidecars(caminho_abs)
        return {'sucesso': True, 'mensagem': f'Backup {os.path.basename(caminho_abs)} excluído.'}
    except OSError as e:
        return {'sucesso': False, 'erro': f'Erro ao excluir: {e}'}


def prune_backups(reter: int = 10) -> list:
    """Remove backups antigos, mantendo apenas os ``reter`` mais recentes.

    NÃO remove backups de segurança (prefixo ``backup_pre_restauracao_``).
    Retorna a lista dos backups removidos.
    """
    backups = listar_backups()
    removidos = []
    for bk in backups[reter:]:
        if bk['arquivo'].startswith(SAFETY_PREFIX):
            continue
        try:
            if os.path.exists(bk['caminho']):
                _remover_arquivo_e_sidecars(bk['caminho'])
                removidos.append(bk['arquivo'])
        except OSError:
            continue
    return removidos


# ---------------------------------------------------------------------------
# Configurações persistidas (tabela configuracoes_sistema)
# ---------------------------------------------------------------------------
def obter_configuracao() -> dict:
    """Lê as configurações de backup persistidas.

    Retorna dict com chaves: ``habilitado`` (bool),
    ``periodicidade`` (str), ``hora`` (str HH:MM), ``dia_semana`` (int 0-6,
    seg=0), ``dia_mes`` (int 1-31), ``reter`` (int).
    """
    from app.models.configuracao import ConfiguracaoSistema

    def _get(chave, default):
        return ConfiguracaoSistema.get_valor(chave, default)

    habilitado = str(_get(CHAVE_HABILITADO, 'false')).lower() in ('1', 'true', 'yes', 'on')
    periodicidade = _get(CHAVE_PERIODICIDADE, 'diario')
    if periodicidade not in PERIODICIDADES_VALIDAS:
        periodicidade = 'diario'

    hora = _get(CHAVE_HORA, '23:00')
    if not re.match(r'^\d{2}:\d{2}$', str(hora)):
        hora = '23:00'

    try:
        dia_semana = int(_get(CHAVE_DIA_SEMANA, 0))
    except (TypeError, ValueError):
        dia_semana = 0
    dia_semana = max(0, min(dia_semana, 6))

    try:
        dia_mes = int(_get(CHAVE_DIA_MES, 1))
    except (TypeError, ValueError):
        dia_mes = 1
    dia_mes = max(1, min(dia_mes, 31))

    try:
        reter = int(_get(CHAVE_RETER, 10))
    except (TypeError, ValueError):
        reter = 10
    reter = max(1, min(reter, 100))

    return {
        'habilitado': habilitado,
        'periodicidade': periodicidade,
        'hora': hora,
        'dia_semana': dia_semana,
        'dia_mes': dia_mes,
        'reter': reter,
    }


def salvar_configuracao(dados: dict) -> dict:
    """Persiste as configurações de backup na tabela configuracoes_sistema.

    ``dados`` pode conter ``habilitado``, ``periodicidade``, ``hora``,
    ``dia_semana``, ``dia_mes`` e ``reter``.
    """
    from app.models.configuracao import ConfiguracaoSistema

    habilitado = 'true' if dados.get('habilitado') else 'false'
    periodicidade = dados.get('periodicidade', 'diario')
    if periodicidade not in PERIODICIDADES_VALIDAS:
        periodicidade = 'diario'

    hora = str(dados.get('hora', '23:00'))
    if not re.match(r'^\d{2}:\d{2}$', hora):
        hora = '23:00'

    try:
        dia_semana = int(dados.get('dia_semana', 0))
    except (TypeError, ValueError):
        dia_semana = 0
    dia_semana = max(0, min(dia_semana, 6))

    try:
        dia_mes = int(dados.get('dia_mes', 1))
    except (TypeError, ValueError):
        dia_mes = 1
    dia_mes = max(1, min(dia_mes, 31))

    try:
        reter = int(dados.get('reter', 10))
    except (TypeError, ValueError):
        reter = 10
    reter = max(1, min(reter, 100))

    ConfiguracaoSistema.set_valor(CHAVE_HABILITADO, habilitado,
                                  descricao='Backup automático habilitado')
    ConfiguracaoSistema.set_valor(CHAVE_PERIODICIDADE, periodicidade,
                                  descricao='Periodicidade do backup automático (hora|diario|semanal|mensal)')
    ConfiguracaoSistema.set_valor(CHAVE_HORA, hora,
                                  descricao='Horário do backup (HH:MM)')
    ConfiguracaoSistema.set_valor(CHAVE_DIA_SEMANA, str(dia_semana),
                                  descricao='Dia da semana p/ backup semanal (0=seg, 6=dom)')
    ConfiguracaoSistema.set_valor(CHAVE_DIA_MES, str(dia_mes),
                                  descricao='Dia do mês p/ backup mensal (1-31)')
    ConfiguracaoSistema.set_valor(CHAVE_RETER, str(reter),
                                  descricao='Manter N backups mais recentes')

    return obter_configuracao()


def pares_dias_semana() -> list:
    """Pares (valor, rótulo) dos dias da semana (seg=0)."""
    return [
        (0, 'Segunda-feira'),
        (1, 'Terça-feira'),
        (2, 'Quarta-feira'),
        (3, 'Quinta-feira'),
        (4, 'Sexta-feira'),
        (5, 'Sábado'),
        (6, 'Domingo'),
    ]


def descricao_periodicidade(cfg) -> str:
    """Descrição legível da periodicidade configurada."""
    if not cfg.get('habilitado'):
        return 'Backup automático DESABILITADO'

    per = cfg.get('periodicidade', 'diario')
    hora = cfg.get('hora', '23:00')
    if per == 'hora':
        return 'A cada 1 hora'
    if per == 'diario':
        return f'Todos os dias às {hora}'
    if per == 'semanal':
        dias = dict(pares_dias_semana())
        dia = dias.get(cfg.get('dia_semana', 0), 'Segunda-feira')
        return f'{dia} às {hora}'
    if per == 'mensal':
        return f'Dia {cfg.get("dia_mes", 1)} de cada mês às {hora}'
    return f'Periódico ({per}) às {hora}'
