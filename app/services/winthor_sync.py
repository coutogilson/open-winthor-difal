"""Serviço de sincronização com Oracle Winthor usando python-oracledb.

Queries SQL centralizadas em ``app/services/query_registry.py``.
A sincronização usa a query de notas com DIFAL positivo, agrupada por
nota (origem: ``query_Consultas_Notas.sql``).

Logs em ``logs/sync.log`` (ver ``app/services/logger_setup.py``).
"""
import os
import re
import oracledb
from datetime import datetime, timedelta, date
from decimal import Decimal

from app import db
from app.models.nota_fiscal import NotaFiscal
from app.models.guia_gnre import GuiaGNRE
from app.models.lancamento import LancamentoWinthor
from app.services.query_registry import (
    QUERY_VERIFICAR_CANCELAMENTOS,
    QUERY_NOTAS_PERIODO,
    QUERY_SYNC_NOTAS,
)
from app.services.logger_setup import get_logger, LOG_DIR, LOG_CAMINHOS
from app.services.filiais_service import FiliaisService
from app.services.config_runtime import obter_janela_cancelamentos_dias
from app.services.sqlite_retry import commit_retry
from config.config import Config

logger = get_logger('winthor_sync', arquivo='sync')

# Teto de expressões numa lista IN do Oracle é 1.000 (ORA-01795). Toda
# consulta com binds dinâmicos em IN deve ser fatiada abaixo disso — 900
# deixa margem e mantém cada round-trip barato.
LIMITE_IN_ORACLE = 900


class WinthorSyncService:
    """
    Serviço de sincronização com Oracle Winthor
    Usando python-oracledb (driver oficial Oracle)
    """

    def __init__(self):
        # Configurações do Oracle (do Config, que lê .env > secrets.toml > config.toml).
        #
        # O DSN só é montado quando host e service existem: a aplicação precisa
        # SUBIR sem Oracle configurado (primeira instalação, tela de
        # configuração, teste sem banco). `oracledb.makedsn(host=None)` estoura
        # TypeError no import do módulo — e este serviço é instanciado no import
        # de `app.routes.integracao`, o que derrubava a criação do app inteira.
        self.db_config = {
            'user': Config.ORACLE_USER,
            'password': Config.ORACLE_PASSWORD,
            'dsn': self._montar_dsn(),
        }
        self.pool = None

    @staticmethod
    def _montar_dsn():
        """Monta o DSN a partir do .env; ``None`` quando o Oracle não está configurado."""
        host = Config.ORACLE_HOST
        service = Config.ORACLE_SERVICE
        if not host or not service:
            return None
        return oracledb.makedsn(
            host=host,
            port=Config.ORACLE_PORT,
            service_name=service
        )

    def conectar(self):
        """
        Estabelece conexão com Oracle usando pool
        python-oracledb já gerencia pool nativamente
        """
        try:
            # Criar pool de conexões
            if not self.pool:
                if not self.db_config['dsn']:
                    self.db_config['dsn'] = self._montar_dsn()
                if not self.db_config['dsn']:
                    logger.error(
                        'Oracle não configurado: defina ORACLE_HOST/ORACLE_SERVICE '
                        'no .env (ou config/secrets.toml).'
                    )
                    return None
                self.pool = oracledb.create_pool(
                    user=self.db_config['user'],
                    password=self.db_config['password'],
                    dsn=self.db_config['dsn'],
                    min=Config.config_data.get('oracle', {}).get('pool_min', 2),
                    max=Config.config_data.get('oracle', {}).get('pool_max', 5),
                    increment=1,
                    getmode=oracledb.POOL_GETMODE_WAIT
                )

            connection = self.pool.acquire()
            logger.debug("Conexão Oracle adquirida (pool)")
            return connection
        except oracledb.Error as e:
            error, = e.args
            logger.error(f"Erro Oracle ao conectar: {error.code} - {error.message}")
            return None

    def liberar_conexao(self, connection):
        """Libera conexão de volta ao pool"""
        if connection:
            try:
                self.pool.release(connection)
            except Exception as e:
                logger.warning(f"Erro ao liberar conexão: {str(e)}")

    def fechar_pool(self):
        """Fecha o pool de conexões"""
        if self.pool:
            self.pool.close()
            logger.debug("Pool de conexões Oracle fechado")

    # ----------------------------------------------------------
    # Sincronização de notas com DIFAL
    # ----------------------------------------------------------
    def sincronizar_notas_difal(self, data_inicio, data_fim, filiais=None):
        """
        Sincroniza notas fiscais com DIFAL do período
        (APENAS LEITURA no Oracle - sem INSERT/UPDATE/DELETE no banco de produção)
        Usa a query agrupada por nota (query_Consultas_Notas.sql).

        ATENÇÃO: Datas são convertidas para ``datetime.date`` antes do bind.
        Isso evita erro ORA-01843 / ORA-01861 causado pela conversão
        implícita de string para DATE dependente do NLS_DATE_FORMAT da sessão.

        Raises:
            RuntimeError: em caso de erro Oracle ou de conexão, para que o
                chamador (painel /integracao) possa exibir a mensagem real
                em vez de "Notas: 0" silencioso.
        """
        if filiais is None:
            # Seleção salva em /configuracao/filiais -> [filiais] codigos ->
            # todas as filiais do ERP (quando os dois primeiros são vazios).
            filiais = FiliaisService.get_filiais_ativas()
        elif isinstance(filiais, str):
            filiais = [filiais]

        if not filiais:
            raise RuntimeError(
                "Nenhuma filial para sincronizar: marque as filiais em "
                "/configuracao/filiais ou preencha [filiais] codigos no "
                "config.toml. Com os dois vazios o sistema usa TODAS as "
                "filiais do ERP — e não foi possível listá-las agora "
                "(Oracle indisponível e cache local vazio?)."
            )

        # Converter datas string 'YYYY-MM-DD' para date (evita NLS_DATE_FORMAT)
        try:
            if isinstance(data_inicio, str):
                data_inicio = datetime.strptime(data_inicio, '%Y-%m-%d').date()
            elif isinstance(data_inicio, datetime):
                data_inicio = data_inicio.date()

            if isinstance(data_fim, str):
                data_fim = datetime.strptime(data_fim, '%Y-%m-%d').date()
            elif isinstance(data_fim, datetime):
                data_fim = data_fim.date()
        except (ValueError, TypeError) as e:
            raise RuntimeError(
                f"Datas inválidas para sincronização (esperado YYYY-MM-DD): "
                f"data_inicio={data_inicio}, data_fim={data_fim} — {str(e)}"
            )

        if data_inicio > data_fim:
            raise RuntimeError(
                f"Data início ({data_inicio}) não pode ser maior que data fim ({data_fim})"
            )

        # Sincronizar dados das filiais (CNPJ/endereço/UF/município) para o XML GNRE
        # (usados no contribuinteEmitente: razaoSocial, endereco, municipio, uf)
        try:
            qtd_filiais = FiliaisService.sincronizar_dados_filiais()
            if qtd_filiais:
                logger.info(f"Dados de {qtd_filiais} filiais sincronizados (cache local)")
        except Exception as e:
            logger.warning(f"Erro ao sincronizar dados de filiais: {str(e)}")

        # Formatar lista de filiais para bind variables
        filiais_placeholders = ','.join([f':filial_{i}' for i in range(len(filiais))])
        query = QUERY_SYNC_NOTAS.format(filiais=filiais_placeholders)

        # Preparar parâmetros (datas como date, não string)
        params = {
            'DATA1': data_inicio,
            'DATA2': data_fim
        }

        # Adicionar filiais como bind variables nomeadas
        for i, filial in enumerate(filiais):
            params[f'filial_{i}'] = str(filial)

        # Log da query e parâmetros (APENAS LEITURA — sem dados sensíveis)
        logger.info(
            f"Sincronizando notas DIFAL | período: {data_inicio.strftime('%d/%m/%Y')} a "
            f"{data_fim.strftime('%d/%m/%Y')} | filiais: {', '.join(map(str, filiais))}"
        )
        logger.debug(f"Query executada --------------------------------------------------")
        logger.debug(query)
        logger.debug(f"Bind params: { {k: (v if k not in ('DATA1', 'DATA2') else v.isoformat()) for k, v in params.items()} }")
        logger.debug(f"------------------------------------------------------------------")

        connection = None
        try:
            connection = self.conectar()
            if not connection:
                raise RuntimeError(
                    f"Falha ao conectar no Oracle. Verifique os logs em "
                    f"{LOG_CAMINHOS['sync']} e as credenciais em .env"
                )

            cursor = connection.cursor()
            cursor.execute(query, params)

            # Obter nomes das colunas
            colunas = [c[0] for c in cursor.description]

            logger.info(f"Query executada com sucesso. Colunas: {len(colunas)}")

            # Processar e salvar (query já vem agrupada por nota)
            notas_processadas = self._processar_resultado(cursor, colunas)

            cursor.close()
            return notas_processadas

        except oracledb.Error as e:
            error, = e.args
            mensagem = f"Erro Oracle na sincronização: {error.code} - {error.message}"
            logger.error(mensagem)
            raise RuntimeError(mensagem)
        except RuntimeError:
            raise
        except Exception as e:
            mensagem = f"Erro na sincronização: {str(e)}"
            logger.error(mensagem)
            raise RuntimeError(mensagem)
        finally:
            self.liberar_conexao(connection)

    def _processar_resultado(self, cursor, colunas):
        """
        Processa resultado do cursor e salva no SQLite.
        A query já retorna 1 linha por nota (agrupada) com os somatórios
        de DIFAL/FCP.
        """
        linhas = cursor.fetchall()
        if not linhas:
            logger.info("Nenhuma linha retornada, nada para processar")
            return []

        # Converter para lista de dicts
        registros = [dict(zip(colunas, linha)) for linha in linhas]
        notas_processadas = []

        for reg in registros:
            numnota = reg['NUMNOTA']
            codfilial = str(reg['CODFILIAL'])

            # Verificar se nota já existe no SQLite
            nota_existente = NotaFiscal.query.filter_by(
                numnota=int(numnota),
                codfilial=codfilial
            ).first()

            if nota_existente:
                nota = self._atualizar_nota_existente(nota_existente, reg)
                logger.info(f"Nota {numnota} (filial {codfilial}) atualizada")
            else:
                nota = self._criar_nova_nota(reg)
                logger.info(f"Nova nota {numnota} (filial {codfilial}) criada")

            if nota:
                notas_processadas.append(nota)

        try:
            # Retry contra disputa de lock do SQLite: a sincronização roda no
            # fluxo automático e pode coincidir com o backup automático
            # (cópia do banco) ou com um processamento manual disparado na
            # tela. Antes, um único "database is locked" abortava a
            # importação inteira de notas.
            commit_retry(operacao='salvar as notas sincronizadas do Winthor')
            logger.info(f"Total de {len(notas_processadas)} notas processadas e salvas no SQLite")
        except Exception as e:
            db.session.rollback()
            logger.error(f"Erro ao commitar: {str(e)}")
            raise RuntimeError(f"Erro ao salvar notas no SQLite: {str(e)}")

        return notas_processadas

    @staticmethod
    def _num(value):
        """Converte valor para float, tratando None e Decimal"""
        if value is None:
            return 0.0
        if isinstance(value, Decimal):
            return float(value)
        return float(value)

    @staticmethod
    def _str(value):
        """Converte valor para string, tratando None"""
        return str(value) if value is not None else None

    @staticmethod
    def _limpar_documento(value):
        """
        Remove máscara de CPF/CNPJ (pontos, barras, traços) e retorna apenas
        dígitos. O Oracle pode devolver CPFCNPJCLIENTE como "128.500.927-46"
        (14 caracteres com máscara). O XSD da GNRE exige apenas dígitos
        (CPF=[0-9]{11}, CNPJ=[0-9]{14}).
        """
        if value is None:
            return None
        limpo = re.sub(r'\D', '', str(value))
        return limpo or None

    @staticmethod
    def _date(value):
        """Converte valor Oracle date para objeto date, tratando None"""
        if value is None:
            return None
        if isinstance(value, datetime):
            return value.date()
        return value

    def _criar_nova_nota(self, reg):
        """Cria nova nota fiscal no SQLite a partir da linha agrupada"""
        try:
            nota = NotaFiscal(
                codfilial=str(reg['CODFILIAL']),
                numtransvenda=int(reg['NUMTRANSVENDA']) if reg['NUMTRANSVENDA'] is not None else None,
                numnota=int(reg['NUMNOTA']),
                data_saida=self._date(reg['DATA']),
                data_emissao=self._date(reg['DATA']),
                especie='NF',
                valor_total=self._num(reg['VLTOTAL']),
                uf_destino=self._str(reg['UF']),
                status='ATIVA',
                tem_difal=True,
                valor_difal_total=self._num(reg['VLICMSPARTDEST']),
                valor_fcp_total=self._num(reg['VLFCPPART']),

                cliente=self._str(reg.get('CLIENTE')),

                # Dados do destinatário (GNRE v2.00)
                chave_nfe=self._str(reg['CHAVENFE']),
                chave_cte=self._str(reg.get('CHAVECTE')),
                cnpj_cliente=self._limpar_documento(reg['CPFCNPJCLIENTE']),
                ie_cliente=self._str(reg['IE']),
                inscrito_uf=self._str(reg['INSCRITO_UF']),
                tipo_pessoa_fj=self._str(reg['TIPOFJ']),
                codibge_destino=self._str(reg['CODIBGE']),
                municipio_destino=self._str(reg['MUNICIPIO']),
                cgc_filial=self._limpar_documento(reg['CGCFILIAL']),
                ie_filial=self._str(reg['IEFILIAL']),
                cep=self._str(reg.get('CEP')),
            )
            db.session.add(nota)
            db.session.flush()  # Para obter o ID
            return nota

        except Exception as e:
            mensagem = f"Erro ao criar nota {reg.get('NUMNOTA')}: {str(e)}"
            logger.error(mensagem)
            db.session.rollback()
            return None

    def _atualizar_nota_existente(self, nota_existente, reg):
        """Atualiza nota fiscal existente com dados da linha agrupada"""
        try:
            nota_existente.valor_total = self._num(reg['VLTOTAL'])
            nota_existente.valor_difal_total = self._num(reg['VLICMSPARTDEST'])
            nota_existente.valor_fcp_total = self._num(reg['VLFCPPART'])
            nota_existente.uf_destino = self._str(reg['UF'])
            nota_existente.cliente = self._str(reg.get('CLIENTE'))

            # Dados do destinatário (GNRE v2.00)
            nota_existente.chave_nfe = self._str(reg['CHAVENFE'])
            nota_existente.chave_cte = self._str(reg.get('CHAVECTE'))
            nota_existente.cnpj_cliente = self._limpar_documento(reg['CPFCNPJCLIENTE'])
            nota_existente.ie_cliente = self._str(reg['IE'])
            nota_existente.inscrito_uf = self._str(reg['INSCRITO_UF'])
            nota_existente.tipo_pessoa_fj = self._str(reg['TIPOFJ'])
            nota_existente.codibge_destino = self._str(reg['CODIBGE'])
            nota_existente.municipio_destino = self._str(reg['MUNICIPIO'])
            nota_existente.cgc_filial = self._limpar_documento(reg['CGCFILIAL'])
            nota_existente.ie_filial = self._str(reg['IEFILIAL'])
            nota_existente.cep = self._str(reg.get('CEP'))

            nota_existente.updated_at = datetime.now()
            nota_existente.ultima_verificacao = datetime.now()
            return nota_existente

        except Exception as e:
            mensagem = f"Erro ao atualizar nota {nota_existente.numnota}: {str(e)}"
            logger.error(mensagem)
            db.session.rollback()
            return None

    # ----------------------------------------------------------
    # Verificação de cancelamentos
    # ----------------------------------------------------------
    def verificar_cancelamentos(self):
        """
        Verifica notas canceladas no Winthor (PCNFSAID.DTCANCEL IS NOT NULL)
        dentro da janela configurada (default 15 dias — /configuracao/parametros).

        A verificação NÃO se limita ao período da sincronização: consulta as
        notas ATIVAS no SQLite, busca no Oracle as canceladas entre
        ``now - janela_dias`` e hoje, e marca nota + guias como CANCELADAS.

        IMPORTANTE (17/08/2026): a versão anterior usava a SINTAXE ERRADA
        ``p.NUMNOTA IN (SELECT ... FROM notas_fiscais)`` — subconsulta na
        tabela SQLite dentro de SQL Oracle (ORA-00942; a verificação NUNCA
        funcionou). Agora os NUMTRANSVENDA das notas ativas são passados como
        BIND VARIABLES (padrão já usado em sincronizar_notas_difal).

        CORREÇÃO (09/12/2026): os binds vão em LOTES de ``LIMITE_IN_ORACLE``
        (900) — um único IN com todas as ativas estourou o teto de 1.000
        expressões do Oracle (ORA-01795) e a verificação ficou morta desde
        10/11/2026 (NF 4178/BA cancelada com guia regenerando em loop).

        Returns:
            list de NotaFiscal com status alterado para 'CANCELADA'
            (com nota.ultima_verificacao/dtcancel preenchidos).
        """
        # Janela configurável (overlay > config.toml; fallback 15 dias)
        janela_dias = max(1, obter_janela_cancelamentos_dias())
        data_limite = datetime.now() - timedelta(days=janela_dias)

        # Buscar notas ATIVAS no SQLite com NUMTRANSVENDA (chave única PCNFSAID).
        # NUMNOTA pode repetir — NUMTRANSVENDA é a chave correta para o DELETE
        # /cancelamento no Oracle.
        notas_ativas = NotaFiscal.query.filter_by(
            status='ATIVA'
        ).filter(
            NotaFiscal.numtransvenda.isnot(None)
        ).all()

        if not notas_ativas:
            logger.info("Nenhuma nota ativa com NUMTRANSVENDA para verificar cancelamento")
            return []

        # Montar binds de NUMTRANSVENDA (:ntv_0, :ntv_1, ...), SEM repetir.
        transvendas = list(dict.fromkeys(
            int(n.numtransvenda) for n in notas_ativas if n.numtransvenda
        ))
        if not transvendas:
            logger.info("Nenhuma nota ativa com NUMTRANSVENDA válido para verificar cancelamento")
            return []

        logger.info(
            f"Verificando cancelamentos | janela={janela_dias} dias | "
            f"data_limite={data_limite.strftime('%d/%m/%Y')} | "
            f"notas_ativas={len(transvendas)}"
        )

        connection = None
        try:
            connection = self.conectar()
            if not connection:
                logger.error("Falha ao conectar no Oracle para verificar cancelamentos")
                raise RuntimeError("Falha ao conectar no Oracle para verificar cancelamentos")

            # CORREÇÃO (09/12/2026, NF 4178/BA): ORA-01795 — o Oracle aceita
            # no máximo 1.000 expressões numa lista IN. Com todas as notas
            # ATIVAS num único ``IN (:ntv_0, ..., :ntv_N)`` a verificação
            # morreu assim que o SQLite passou de 1.000 ativas (backup de
            # 09/12: 1.644; logs desde 10/11/2026, a cada 5 min) — nenhuma
            # nota cancelada no Winthor era mais detectada, e a reconsulta
            # automática seguia regenerando guias para nota cancelada.
            # Chunking em 900 por consulta (margem sobre o teto do Oracle).
            registros = []
            cursor = connection.cursor()
            for inicio in range(0, len(transvendas), LIMITE_IN_ORACLE):
                lote = transvendas[inicio:inicio + LIMITE_IN_ORACLE]
                placeholders = ','.join([f':ntv_{i}' for i in range(len(lote))])
                query = QUERY_VERIFICAR_CANCELAMENTOS.format(
                    numtransvenda=placeholders
                )
                params = {'data_limite': data_limite}
                for i, ntv in enumerate(lote):
                    params[f'ntv_{i}'] = ntv

                cursor.execute(query, params)
                colunas = [c[0] for c in cursor.description]
                registros.extend(dict(zip(colunas, row)) for row in cursor.fetchall())
            cursor.close()

            # Mapa NUMTRANSVENDA -> nota ativa (evita lookup N+1)
            notas_por_transvenda = {int(n.numtransvenda): n for n in notas_ativas}

            notas_canceladas = []

            for reg in registros:
                numtransvenda = int(reg['NUMTRANSVENDA'])
                nota = notas_por_transvenda.get(numtransvenda)

                if not nota:
                    logger.warning(
                        f"Cancelamento de NUMTRANSVENDA {numtransvenda} "
                        f"não encontrado no SQLite (pode ter sido limpo)"
                    )
                    continue

                numnota = int(reg['NUMNOTA'])
                codfilial = str(reg['CODFILIAL'])
                dtcancel = reg.get('DTCANCEL')
                obs = reg.get('OBS')

                logger.warning(
                    f"Nota {numnota} - Filial {codfilial} foi CANCELADA no Winthor "
                    f"(DTCANCEL={dtcancel})"
                )

                nota.status = 'CANCELADA'
                nota.updated_at = datetime.now()
                nota.ultima_verificacao = datetime.now()

                # Cancelar TODAS as guias relacionadas NÃO pagas (inclui
                # PENDENTE/EMITIDA/EM_PROCESSAMENTO/ERRO/SEM_GNRE — guias
                # CANCELADAS antigas e PAGA ficam preservadas).
                #
                # EXCEÇÃO (17/08/2026): guias com lançamento PCLANC ATIVO
                # (status != 'CANCELADO') NÃO são canceladas aqui — permanecem
                # EMITIDA/PENDENTE até o lançamento ser excluído do PCLANC.
                # Após o DELETE, ``excluir_lancamento_nao_pago()`` marca a guia
                # como CANCELADA. Isso mantém a guia da nota 2314 como EMITIDA
                # enquanto o PCLANC existir.
                guias_para_cancelar = GuiaGNRE.query.filter_by(
                    nota_id=nota.id
                ).filter(
                    GuiaGNRE.status.in_(
                        ['PENDENTE', 'EMITIDA', 'EM_PROCESSAMENTO', 'ERRO', 'SEM_GNRE']
                    ),
                    ~GuiaGNRE.lancamentos.any(
                        LancamentoWinthor.status != 'CANCELADO'
                    ),
                ).all()

                preservadas = GuiaGNRE.query.filter_by(nota_id=nota.id).filter(
                    GuiaGNRE.status.in_(
                        ['PENDENTE', 'EMITIDA', 'EM_PROCESSAMENTO', 'ERRO', 'SEM_GNRE']
                    ),
                    GuiaGNRE.lancamentos.any(
                        LancamentoWinthor.status != 'CANCELADO'
                    ),
                ).count()

                for guia in guias_para_cancelar:
                    guia.status = 'CANCELADA'
                    guia.motivo_cancelamento = (
                        f"Nota fiscal {numnota} cancelada no Winthor"
                        + (f" (DTCANCEL {dtcancel.strftime('%d/%m/%Y')})" if dtcancel else "")
                    )

                if preservadas:
                    logger.warning(
                        f"Nota {numnota}: {preservadas} guia(s) preservada(s) "
                        f"com lançamento PCLANC ativo (aguarda exclusão do PCLANC)"
                    )

                notas_canceladas.append(nota)

            commit_retry(operacao='salvar os cancelamentos detectados no Winthor')
            logger.info(
                f"Total de {len(notas_canceladas)} notas marcadas como canceladas"
            )
            return notas_canceladas

        except RuntimeError:
            raise
        except Exception as e:
            db.session.rollback()
            logger.error(f"Erro ao verificar cancelamentos: {str(e)}")
            raise RuntimeError(f"Erro ao verificar cancelamentos: {str(e)}")
        finally:
            self.liberar_conexao(connection)

    # ----------------------------------------------------------
    # Busca simplificada de notas por período
    # ----------------------------------------------------------
    def buscar_notas_por_periodo(self, data_inicial, data_final):
        """
        Busca simplificada de notas por período
        Útil para consultas no dashboard
        (APENAS LEITURA)
        """
        connection = None
        try:
            connection = self.conectar()
            if not connection:
                logger.error("Falha ao conectar no Oracle para buscar notas por período")
                raise RuntimeError("Falha ao conectar no Oracle para buscar notas por período")

            cursor = connection.cursor()
            cursor.execute(QUERY_NOTAS_PERIODO, {
                'data_inicial': data_inicial,
                'data_final': data_final
            })
            colunas = [c[0] for c in cursor.description]
            registros = [dict(zip(colunas, row)) for row in cursor.fetchall()]
            cursor.close()
            logger.info(f"Busca simplificada: {len(registros)} registros retornados")
            return registros
        except oracledb.Error as e:
            error, = e.args
            mensagem = f"Erro Oracle ao buscar notas por período: {error.code} - {error.message}"
            logger.error(mensagem)
            raise RuntimeError(mensagem)
        except RuntimeError:
            raise
        except Exception as e:
            mensagem = f"Erro ao buscar notas por período: {str(e)}"
            logger.error(mensagem)
            raise RuntimeError(mensagem)
        finally:
            self.liberar_conexao(connection)